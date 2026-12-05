"""Evaluate forecasters on one or more instruments with leakage-safe chronological splits.

Protocol (model selection):
  1. Split boundaries are calendar DATES shared by every instrument in the experiment, so a
     pooled model never trains on one symbol's future while being scored on another's past.
  2. Walk-forward (expanding) folds over train+validation -> fold metrics + mean.
  3. Fit on train, score on validation.
  4. Every model is compared with the historical-mean reference on the same rows
     (Diebold–Mariano test + block-bootstrap CI of the relative MAE change).
  5. Intervals are also reported after conformal calibration (CQR). Calibration scores come
     only from walk-forward predictions whose labels are realised before the validation start.
The test segment is scored ONLY when `evaluate_test=True` (after model choices are frozen).
"""

from __future__ import annotations

import platform
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

from finsight.forecasting.base import Forecaster, feature_cols, save_artifacts
from finsight.forecasting.baselines import HistoricalMean
from finsight.forecasting.features import FeatureConfig, MarketContext, build_features_v2, drop_warmup
from finsight.forecasting.metrics import (adaptive_conformal, compare_to_reference, conformalize, evaluate,
                                          interval_metrics)
from finsight.forecasting.splits import (DateBoundaries, Split, SplitConfig, split_by_dates,
                                         universe_boundaries, walk_forward_by_dates)
from finsight.forecasting.targets import TARGET_NAME, make_dataset

REFERENCE = "historical_mean"
MIN_CALIBRATION_ROWS = 50


@dataclass
class ModelRun:
    model_name: str
    model_version: str
    params: dict
    metrics: dict
    predictions: pd.DataFrame  # segment, fold, session_date, target_date, y_true, y_pred, q10, q50, q90
    runtime_ms: float
    artifacts: dict = field(default_factory=dict)  # {segment: {dir, files: {name: sha256}}}


@dataclass
class EvaluationResult:
    target: str
    horizon: int
    feature_config: dict
    split_config: dict
    boundaries: dict
    rows: int
    warmup_dropped: int
    purged: int
    first_session: str
    last_session: str
    test_evaluated: bool
    runs: list[ModelRun] = field(default_factory=list)
    hardware: dict = field(default_factory=lambda: {"python": platform.python_version(),
                                                    "machine": platform.machine(),
                                                    "processor": platform.processor() or None,
                                                    "device": "cpu"})


@dataclass
class SymbolInput:
    bars: pd.DataFrame
    feature_cfg: FeatureConfig = FeatureConfig()
    context: MarketContext | None = None
    is_index: bool = False
    is_india: bool = False


@dataclass
class _Prepared:
    data: pd.DataFrame
    split: Split
    dev: pd.DataFrame
    history: pd.DataFrame
    warm: int
    flags: dict


def _pred_frame(segment: str, fold, rows: pd.DataFrame, fc) -> pd.DataFrame:
    return pd.DataFrame({
        "segment": segment,
        "fold": fold,
        "session_date": rows["session_date"].to_numpy(),
        "target_date": rows["target_date"].to_numpy(),
        "y_true": rows["y"].to_numpy(),
        "y_pred": fc.point.to_numpy(),
        "q10": fc.quantiles[0.1].to_numpy() if 0.1 in fc.quantiles else None,
        "q50": fc.quantiles[0.5].to_numpy() if 0.5 in fc.quantiles else None,
        "q90": fc.quantiles[0.9].to_numpy() if 0.9 in fc.quantiles else None,
    })


def _fold_metrics(k, tr, ev, fc) -> dict:
    return evaluate(ev["y"], fc) | {"fold": k, "train_rows": len(tr),
                                    "eval_start": str(ev["session_date"].iloc[0]),
                                    "eval_end": str(ev["session_date"].iloc[-1])}


def _mean_metrics(folds: list[dict]) -> dict:
    keys = ["mae", "rmse", "mae_bps", "rmse_bps", "directional_accuracy", "coverage_80"]
    out = {}
    for k in keys:
        vals = [f[k] for f in folds if f.get(k) is not None]
        out[k] = sum(vals) / len(vals) if vals else None
    out["n"] = sum(f["n"] for f in folds)
    return out


def _prepare(inp: SymbolInput, horizon: int) -> tuple[pd.DataFrame, int]:
    feats = build_features_v2(inp.bars, inp.feature_cfg, inp.context)
    feats, warm = drop_warmup(feats)
    return make_dataset(inp.bars, feats, horizon), warm


def _save(model, directory: Path | None) -> dict:
    if directory is None:
        return {}
    files = save_artifacts(model, directory)
    return {"dir": directory.as_posix(), "files": files} if files else {}


# ---- per-symbol (independent) models -------------------------------------------------------

def _run_single(factory, p: _Prepared, b: DateBoundaries, evaluate_test: bool, art_dir: Path | None) -> ModelRun:
    t0 = time.perf_counter()
    preds, folds = [], []
    for k, tr, ev in walk_forward_by_dates(p.dev, b):
        m: Forecaster = factory().fit(tr, p.history)
        fc = m.predict(ev, p.history)
        folds.append(_fold_metrics(k, tr, ev, fc))
        preds.append(_pred_frame("walk_forward", k, ev, fc))
    model = factory().fit(p.split.train, p.history)
    fc_val = model.predict(p.split.validation, p.history)
    metrics = {"walk_forward": {"folds": folds, "mean": _mean_metrics(folds)},
               "validation": evaluate(p.split.validation["y"], fc_val), "test": None}
    preds.append(_pred_frame("validation", None, p.split.validation, fc_val))
    artifacts = {}
    if (a := _save(model, art_dir / model.name / "fit_for_validation" if art_dir else None)):
        artifacts["validation"] = a
    if evaluate_test:
        final = factory().fit(p.dev, p.history)
        fc_test = final.predict(p.split.test, p.history)
        metrics["test"] = evaluate(p.split.test["y"], fc_test)
        preds.append(_pred_frame("test", None, p.split.test, fc_test))
        if (a := _save(final, art_dir / model.name / "fit_for_test" if art_dir else None)):
            artifacts["test"] = a
    return ModelRun(model.name, model.version, model.params(), metrics, pd.concat(preds, ignore_index=True),
                    round((time.perf_counter() - t0) * 1000, 1), artifacts)


# ---- pooled models: one model trained on every symbol's training rows ------------------------

def _pooled_frame(prepared: dict[str, _Prepared], part, cols: list[str]) -> pd.DataFrame:
    frames = []
    for sym, p in prepared.items():
        f = part(sym, p)
        if f is None or not len(f):
            continue
        f = f[["session_date", "target_date", "y", *cols]].copy()
        for flag, v in p.flags.items():
            f[flag] = float(v)
        f["symbol"] = sym
        frames.append(f)
    # Sort by date so early-stopping slices are chronological across symbols.
    return pd.concat(frames).sort_values(["session_date", "symbol"], kind="stable").reset_index(drop=True)


def _with_flags(rows: pd.DataFrame, p: _Prepared, cols: list[str], symbol: str) -> pd.DataFrame:
    out = rows[["session_date", "target_date", "y", *cols]].copy()
    for flag, v in p.flags.items():
        out[flag] = float(v)
    out["symbol"] = symbol  # not a feature (feature_cols skips it); models that read history need it
    return out


def _run_pooled(factory, prepared: dict[str, _Prepared], b: DateBoundaries, evaluate_test: bool,
                art_dir: Path | None) -> dict[str, ModelRun]:
    t0 = time.perf_counter()
    cols = sorted(set.intersection(*(set(feature_cols(p.data)) for p in prepared.values())))
    # Models that read each symbol's past (e.g. Qwen) get the label-free histories too.
    hist = {s: p.history for s, p in prepared.items()} if getattr(factory, "needs_history", False) else None

    def fit(frame):
        return factory().fit(frame, hist) if hist is not None else factory().fit(frame)

    def predict(m, frame):
        return m.predict(frame, hist) if hist is not None else m.predict(frame)

    preds = {s: [] for s in prepared}
    folds = {s: [] for s in prepared}
    fold_iters = {s: {k: (tr, ev) for k, tr, ev in walk_forward_by_dates(p.dev, b)} for s, p in prepared.items()}
    for k in range(len(b.fold_starts)):
        train = _pooled_frame(prepared, lambda s, p: fold_iters[s].get(k, (None, None))[0], cols)
        if not len(train):
            continue
        m = fit(train)
        for s, p in prepared.items():
            if k not in fold_iters[s]:
                continue
            tr, ev = fold_iters[s][k]
            fc = predict(m, _with_flags(ev, p, cols, s))
            folds[s].append(_fold_metrics(k, tr, ev, fc))
            preds[s].append(_pred_frame("walk_forward", k, ev, fc))

    model = fit(_pooled_frame(prepared, lambda s, p: p.split.train, cols))
    final = None
    if evaluate_test:
        final = fit(_pooled_frame(prepared, lambda s, p: p.dev, cols))
    artifacts = {}
    if (a := _save(model, art_dir / model.name / "fit_for_validation" if art_dir else None)):
        artifacts["validation"] = a
    if final is not None and (a := _save(final, art_dir / model.name / "fit_for_test" if art_dir else None)):
        artifacts["test"] = a
    runtime = round((time.perf_counter() - t0) * 1000, 1)

    out = {}
    for s, p in prepared.items():
        fc_val = predict(model, _with_flags(p.split.validation, p, cols, s))
        metrics = {"walk_forward": {"folds": folds[s], "mean": _mean_metrics(folds[s])},
                   "validation": evaluate(p.split.validation["y"], fc_val), "test": None}
        rows = preds[s] + [_pred_frame("validation", None, p.split.validation, fc_val)]
        if final is not None:
            fc_test = predict(final, _with_flags(p.split.test, p, cols, s))
            metrics["test"] = evaluate(p.split.test["y"], fc_test)
            rows.append(_pred_frame("test", None, p.split.test, fc_test))
        params = model.params() | {"pooled_symbols": sorted(prepared), "pooled_features": cols,
                                   "shared_runtime_ms": runtime}
        out[s] = ModelRun(model.name, model.version, params, metrics, pd.concat(rows, ignore_index=True),
                          runtime, artifacts)
    return out


# ---- reference comparison and conformal calibration -------------------------------------------

def _reference_predictions(p: _Prepared, b: DateBoundaries, evaluate_test: bool) -> pd.DataFrame:
    rows = []
    for k, tr, ev in walk_forward_by_dates(p.dev, b):
        rows.append(_pred_frame("walk_forward", k, ev, HistoricalMean().fit(tr).predict(ev)))
    rows.append(_pred_frame("validation", None, p.split.validation,
                            HistoricalMean().fit(p.split.train).predict(p.split.validation)))
    if evaluate_test:
        rows.append(_pred_frame("test", None, p.split.test, HistoricalMean().fit(p.dev).predict(p.split.test)))
    return pd.concat(rows, ignore_index=True)


def _augment(run: ModelRun, ref: pd.DataFrame, b: DateBoundaries) -> None:
    pr = run.predictions
    if run.model_name != REFERENCE:
        merged = pr.merge(ref[["segment", "session_date", "y_pred"]], on=["segment", "session_date"],
                          suffixes=("", "_ref"))
        for seg, key in (("validation", "validation"), ("test", "test"), ("walk_forward", "walk_forward")):
            m = merged[merged["segment"] == seg]
            if len(m) and run.metrics.get(key) is not None:
                target = run.metrics[key] if key != "walk_forward" else run.metrics["walk_forward"]
                target["vs_reference"] = compare_to_reference(m["y_true"], m["y_pred"], m["y_pred_ref"])

    cal = pr[(pr["segment"] == "walk_forward") & (pd.to_datetime(pr["target_date"]) < pd.Timestamp(b.validation_start))]
    cal = cal.dropna(subset=["q10", "q90"])
    if len(cal) < MIN_CALIBRATION_ROWS:
        return
    c = conformalize(cal["y_true"], cal["q10"], cal["q90"], 0.8)
    cal_scores = np.maximum(cal["q10"] - cal["y_true"], cal["y_true"] - cal["q90"]).to_numpy()
    for seg in ("validation", "test"):
        part = pr[pr["segment"] == seg].dropna(subset=["q10", "q90"]).sort_values("session_date")
        if len(part) and run.metrics.get(seg) is not None:
            run.metrics[seg]["conformal"] = interval_metrics(part["y_true"], part["q10"] - c, part["q90"] + c) | {
                "correction_bps": c * 1e4, "calibration_n": int(len(cal)),
                "method": "CQR on walk-forward predictions realised before validation start"}
            run.metrics[seg]["conformal_adaptive"] = adaptive_conformal(
                cal_scores, part["y_true"], part["q10"], part["q90"], 0.8)


# ---- entry points -----------------------------------------------------------------------------

def evaluate_universe(
    inputs: dict[str, SymbolInput],
    model_factories: dict[str, type],
    *,
    horizon: int = 1,
    split_cfg: SplitConfig = SplitConfig(),
    n_folds: int = 5,
    min_train: int = 250,
    evaluate_test: bool = False,
    artifact_dirs: dict[str, Path] | None = None,
    pooled_artifact_dir: Path | None = None,
    only: set[str] | None = None,
) -> dict[str, EvaluationResult]:
    """Evaluate per-symbol and pooled models on shared date boundaries. Returns one
    EvaluationResult per symbol in `only` (default: all inputs).

    Boundaries and pooled training always use *all* `inputs`, so re-running a single symbol
    gives the same split dates (and comparable metrics) as a full run."""
    prepared: dict[str, _Prepared] = {}
    datasets = {s: _prepare(inp, horizon) for s, inp in inputs.items()}
    report = set(inputs) if only is None else set(only)
    if not report <= set(inputs):
        raise ValueError(f"unknown symbols in `only`: {sorted(report - set(inputs))}")
    b = universe_boundaries(np.concatenate([d["session_date"].to_numpy() for d, _ in datasets.values()]),
                            split_cfg, n_folds, min_train)
    for s, (data, warm) in datasets.items():
        split = split_by_dates(data, b, split_cfg.embargo)
        if not len(split.train) or not len(split.validation):
            raise ValueError(f"{s}: no rows in train or validation for the shared boundaries")
        dev = pd.concat([split.train, split.validation]).sort_values("session_date")
        history = data[["session_date", *feature_cols(data)]].copy()  # label-free
        flags = {"is_index": inputs[s].is_index, "is_india": inputs[s].is_india}
        prepared[s] = _Prepared(data, split, dev, history, warm, flags)

    results = {}
    for s, p in prepared.items():
        if s not in report:
            continue
        results[s] = EvaluationResult(
            target=f"{TARGET_NAME}_{horizon}", horizon=horizon, feature_config=inputs[s].feature_cfg.to_dict(),
            split_config=split_cfg.to_dict() | {"n_folds": n_folds, "min_train_dates": min_train,
                                                "boundaries_scope": sorted(inputs)},
            boundaries=b.to_dict(), rows=len(p.data), warmup_dropped=p.warm, purged=p.split.purged,
            first_session=str(p.data["session_date"].iloc[0]), last_session=str(p.data["session_date"].iloc[-1]),
            test_evaluated=evaluate_test)

    for name, factory in model_factories.items():
        if getattr(factory, "pooled", False):
            for s, run in _run_pooled(factory, prepared, b, evaluate_test, pooled_artifact_dir).items():
                if s in report:
                    results[s].runs.append(run)
        else:
            for s, p in prepared.items():
                if s not in report:
                    continue
                art = artifact_dirs.get(s) if artifact_dirs else None
                results[s].runs.append(_run_single(factory, p, b, evaluate_test, art))

    for s, p in prepared.items():
        if s not in report:
            continue
        ref = _reference_predictions(p, b, evaluate_test)
        for run in results[s].runs:
            _augment(run, ref, b)
            if "device" in run.params:
                results[s].hardware["device"] = run.params["device"]
    return results


def evaluate_models(
    bars: pd.DataFrame,
    model_factories: dict[str, type],
    *,
    horizon: int = 1,
    feature_cfg: FeatureConfig = FeatureConfig(),
    split_cfg: SplitConfig = SplitConfig(),
    n_folds: int = 5,
    min_train: int = 250,
    evaluate_test: bool = False,
    artifact_root: Path | None = None,
    context: MarketContext | None = None,
) -> EvaluationResult:
    """Single-instrument convenience wrapper around `evaluate_universe`."""
    res = evaluate_universe({"_": SymbolInput(bars, feature_cfg, context)}, model_factories, horizon=horizon,
                            split_cfg=split_cfg, n_folds=n_folds, min_train=min_train,
                            evaluate_test=evaluate_test,
                            artifact_dirs={"_": artifact_root} if artifact_root else None,
                            pooled_artifact_dir=artifact_root)
    return res["_"]
