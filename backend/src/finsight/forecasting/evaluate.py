"""Evaluate forecasters on one instrument with leakage-safe chronological splits.

Default protocol (model selection):
  1. walk-forward (expanding) folds over train+validation -> fold metrics + mean
  2. fit on train, score on validation
The test segment is scored ONLY when `evaluate_test=True` (after model choices are
frozen). Test rows are never used for fitting or tuning, and the run records
whether the test set was opened.
"""

from __future__ import annotations

import platform
import time
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

from finsight.forecasting.base import Forecaster, feature_cols, save_artifacts
from finsight.forecasting.features import FeatureConfig, build_features, drop_warmup
from finsight.forecasting.metrics import evaluate
from finsight.forecasting.splits import SplitConfig, chronological_split, walk_forward
from finsight.forecasting.targets import TARGET_NAME, make_dataset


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


def _mean_metrics(folds: list[dict]) -> dict:
    keys = ["mae", "rmse", "mae_bps", "rmse_bps", "directional_accuracy", "coverage_80"]
    out = {}
    for k in keys:
        vals = [f[k] for f in folds if f.get(k) is not None]
        out[k] = sum(vals) / len(vals) if vals else None
    out["n"] = sum(f["n"] for f in folds)
    return out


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
) -> EvaluationResult:
    feats = build_features(bars, feature_cfg)
    feats, warm = drop_warmup(feats)
    data = make_dataset(bars, feats, horizon)
    split = chronological_split(data, split_cfg)
    dev = pd.concat([split.train, split.validation]).sort_values("session_date")
    # Label-free feature history for lookback windows (sequence models only read rows <= cutoff).
    history = data[["session_date", *feature_cols(data)]].copy()

    result = EvaluationResult(
        target=f"{TARGET_NAME}_{horizon}", horizon=horizon, feature_config=feature_cfg.to_dict(),
        split_config=split_cfg.to_dict(), boundaries=split.boundaries, rows=len(data),
        warmup_dropped=warm, purged=split.purged,
        first_session=str(data["session_date"].iloc[0]), last_session=str(data["session_date"].iloc[-1]),
        test_evaluated=evaluate_test,
    )

    for name, factory in model_factories.items():
        t0 = time.perf_counter()
        preds, fold_metrics = [], []
        for k, tr, ev in walk_forward(dev, n_folds=n_folds, min_train=min_train):
            model: Forecaster = factory().fit(tr, history)
            fc = model.predict(ev, history)
            fold_metrics.append(evaluate(ev["y"], fc) | {"fold": k, "train_rows": len(tr),
                                                          "eval_start": str(ev["session_date"].iloc[0]),
                                                          "eval_end": str(ev["session_date"].iloc[-1])})
            preds.append(_pred_frame("walk_forward", k, ev, fc))

        model = factory().fit(split.train, history)
        fc_val = model.predict(split.validation, history)
        metrics = {"walk_forward": {"folds": fold_metrics, "mean": _mean_metrics(fold_metrics)},
                   "validation": evaluate(split.validation["y"], fc_val),
                   "test": None}
        preds.append(_pred_frame("validation", None, split.validation, fc_val))

        if evaluate_test:
            # Frozen protocol: refit on train+validation, score once on the untouched test set.
            final = factory().fit(dev, history)
            fc_test = final.predict(split.test, history)
            metrics["test"] = evaluate(split.test["y"], fc_test)
            preds.append(_pred_frame("test", None, split.test, fc_test))

        artifacts = {}
        if artifact_root is not None:
            saved = [("validation", model)] + ([("test", final)] if evaluate_test else [])
            for seg, m in saved:
                d = artifact_root / model.name / f"fit_for_{seg}"
                files = save_artifacts(m, d)
                if files:
                    artifacts[seg] = {"dir": d.as_posix(), "files": files}
        params = model.params()
        if "device" in params:
            result.hardware["device"] = params["device"]
        result.runs.append(ModelRun(
            model_name=model.name, model_version=model.version, params=params,
            metrics=metrics, predictions=pd.concat(preds, ignore_index=True),
            runtime_ms=round((time.perf_counter() - t0) * 1000, 1), artifacts=artifacts))
    return result
