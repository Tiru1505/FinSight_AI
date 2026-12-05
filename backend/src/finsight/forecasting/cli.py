"""Evaluate forecasting models on stored bars and save runs, predictions and artifacts.

    finsight-forecast                                   # all symbols, all models, horizon 1
    finsight-forecast --symbols AAPL ^NSEI --models xgboost lstm
    finsight-forecast --evaluate-test                   # opens the sealed test set; only once models are frozen

Each invocation creates one batch of runs; earlier batches are kept for comparison.
Fitted models are written to models/<batch_id>/<SYMBOL>/<model>/ (git-ignored).
"""

from __future__ import annotations

import argparse
import logging
import sys
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date

from sqlalchemy.orm import sessionmaker

from finsight.core.config import REPO_ROOT
from finsight.data.symbols import STARTER_UNIVERSE, get_instrument
from finsight.forecasting.evaluate import ModelRun, SymbolInput, evaluate_universe
from finsight.forecasting.features import FEATURE_VERSION_V2, FeatureConfig, MarketContext
from finsight.forecasting.registry import MODEL_NAMES, model_factories
from finsight.forecasting.store import load_bars, save_result

log = logging.getLogger("finsight.forecast")
MODELS_ROOT = REPO_ROOT / "models"
MIN_BARS = 400


@dataclass
class SymbolOutcome:
    symbol: str
    status: str  # done | skipped | failed
    runs: list[ModelRun]
    run_ids: list[str]
    message: str | None = None


MARKET_INDEX = {"india": "^NSEI", "usa": "^GSPC"}


def _context(spec, bars_by_symbol: dict) -> MarketContext | None:
    """Own-market index (equities only) and the other market's index, from stored bars."""
    other = "usa" if spec.market == "india" else "india"
    own_idx = None if spec.kind == "index" else bars_by_symbol.get(MARKET_INDEX[spec.market])
    foreign = bars_by_symbol.get(MARKET_INDEX[other])
    if foreign is None or (spec.kind == "equity" and own_idx is None):
        return None
    fspec = get_instrument(MARKET_INDEX[other])
    return MarketContext(own_index=own_idx, foreign_index=foreign, own_tz=spec.timezone,
                         own_close=spec.session_close, foreign_tz=fspec.timezone, foreign_close=fspec.session_close)


def run_forecasts(factory: sessionmaker, symbols: list[str], models: list[str] | None = None, *,
                  horizon: int = 1, folds: int = 5, min_train: int = 750, features: str = "v2",
                  evaluate_test: bool = False, batch_id: str | None = None, data_until=None,
                  on_progress: Callable[[str], None] | None = None) -> tuple[str, list[SymbolOutcome]]:
    """Evaluate `models` for `symbols`. Split dates come from every configured instrument with
    data (so a one-symbol re-run uses the same boundaries as a full run) and pooled models
    train on all of them. Results are saved in one transaction per symbol."""
    batch = batch_id or str(uuid.uuid4())
    factories = model_factories(models)
    outcomes: list[SymbolOutcome] = []

    with factory() as session:
        loaded = {i.symbol: load_bars(session, i.symbol) for i in STARTER_UNIVERSE}
    if data_until is not None:  # reproduce an earlier batch's data window (split dates depend on it)
        loaded = {s: (inst, b[b["session_date"] <= data_until].reset_index(drop=True)) for s, (inst, b) in loaded.items()}
    bars_by_symbol = {s: b for s, (_, b) in loaded.items() if len(b) >= MIN_BARS}
    for s in symbols:
        if s not in bars_by_symbol:
            outcomes.append(SymbolOutcome(s, "skipped", [], [], f"only {len(loaded[s][1])} stored bars (< {MIN_BARS})"))
    wanted = [s for s in symbols if s in bars_by_symbol]
    if not wanted:
        return batch, outcomes

    inputs = {}
    for s, bars in bars_by_symbol.items():
        spec = get_instrument(s)
        ctx = _context(spec, bars_by_symbol) if features == "v2" else None
        cfg = FeatureConfig(use_volume=spec.kind == "equity",
                            version=FEATURE_VERSION_V2 if ctx is not None else FeatureConfig().version)
        inputs[s] = SymbolInput(bars, cfg, ctx, is_index=spec.kind == "index", is_india=spec.market == "india")

    if on_progress:
        on_progress(f"training {', '.join(factories)} for {', '.join(wanted)}")
    try:
        results = evaluate_universe(
            inputs, factories, horizon=horizon, n_folds=folds, min_train=min_train, evaluate_test=evaluate_test,
            artifact_dirs={s: MODELS_ROOT / batch / get_instrument(s).safe_name for s in inputs},
            pooled_artifact_dir=MODELS_ROOT / batch / "_pooled", only=set(wanted))
    except Exception as exc:
        log.exception("evaluation failed")
        return batch, outcomes + [SymbolOutcome(s, "failed", [], [], f"{type(exc).__name__}: {exc}") for s in wanted]

    for s in wanted:
        try:
            with factory.begin() as session:
                inst, bars = loaded[s]
                ids = save_result(session, inst, bars, results[s], batch_id=batch)
            outcomes.append(SymbolOutcome(s, "done", results[s].runs, ids))
        except Exception as exc:  # isolate per symbol; surfaced in the summary and job record
            log.exception("%s failed to save", s)
            outcomes.append(SymbolOutcome(s, "failed", [], [], f"{type(exc).__name__}: {exc}"))
    return batch, outcomes


def _fmt(v, pct=False):
    if v is None:
        return "   n/a"
    return f"{v * 100:6.1f}" if pct else f"{v:6.1f}"


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--symbols", nargs="+")
    p.add_argument("--models", nargs="+", choices=MODEL_NAMES, help="default: all")
    p.add_argument("--horizon", type=int, default=1)
    p.add_argument("--folds", type=int, default=5)
    p.add_argument("--min-train", type=int, default=750, help="dates before the first walk-forward block")
    p.add_argument("--features", choices=["v1", "v2"], default="v2", help="v2 adds market context")
    p.add_argument("--evaluate-test", action="store_true",
                   help="score the untouched test segment (do this once, after model choices are frozen)")
    p.add_argument("--data-until", type=date.fromisoformat,
                   help="use bars up to this date only, e.g. to match an earlier batch's split dates")
    p.add_argument("--database-url")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    try:
        symbols = [get_instrument(s).symbol for s in args.symbols] if args.symbols else [
            i.symbol for i in STARTER_UNIVERSE]
    except ValueError as exc:
        log.error("%s", exc)
        return 2
    if args.evaluate_test:
        log.warning("--evaluate-test: scoring the sealed test segment. Don't tune anything afterwards.")

    from finsight.db.session import make_engine, make_session_factory
    factory = make_session_factory(make_engine(args.database_url))
    batch, outcomes = run_forecasts(factory, symbols, args.models, horizon=args.horizon, folds=args.folds,
                                    min_train=args.min_train, features=args.features,
                                    evaluate_test=args.evaluate_test, on_progress=log.info,
                                    data_until=args.data_until)

    print(f"\nbatch {batch}")
    print(f"{'symbol':<12}{'model':<16}{'val MAE bp':>11}{'vs mean':>9}{'DM p':>7}{'dir acc %':>10}"
          f"{'cov80 %':>9}{'cqr80 %':>9}{'WF MAE bp':>10}{'test MAE bp':>12}{'secs':>7}")
    for o in outcomes:
        if o.status != "done":
            print(f"{o.symbol:<12}{o.status}: {o.message}")
            continue
        for run in o.runs:
            v, wf, t = run.metrics["validation"], run.metrics["walk_forward"]["mean"], run.metrics["test"]
            ref = v.get("vs_reference") or {}
            rel = ref.get("bootstrap", {}).get("rel_mae_change")
            rel_s = f"{rel * 100:+7.1f}%" if rel is not None else "     ref"
            p_s = f"{ref['p_value']:7.3f}" if ref.get("p_value") is not None else "      -"
            cqr = (v.get("conformal") or {}).get("coverage_80")
            print(f"{o.symbol:<12}{run.model_name:<16}{_fmt(v['mae_bps']):>11}{rel_s:>9}{p_s:>7}"
                  f"{_fmt(v['directional_accuracy'], True):>10}{_fmt(v.get('coverage_80'), True):>9}"
                  f"{_fmt(cqr, True):>9}{_fmt(wf['mae_bps']):>10}{_fmt(t['mae_bps'] if t else None):>12}"
                  f"{run.runtime_ms / 1000:7.1f}")
    print("\nMetrics are on next-session log returns (bp = basis points). Research estimates, "
          "not trading signals.")
    return 0 if all(o.status == "done" for o in outcomes) else 1


if __name__ == "__main__":
    sys.exit(main())
