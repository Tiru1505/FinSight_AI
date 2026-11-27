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

from sqlalchemy.orm import sessionmaker

from finsight.core.config import REPO_ROOT
from finsight.data.symbols import STARTER_UNIVERSE, get_instrument
from finsight.forecasting.evaluate import ModelRun, evaluate_models
from finsight.forecasting.features import FeatureConfig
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


def run_forecasts(factory: sessionmaker, symbols: list[str], models: list[str] | None = None, *,
                  horizon: int = 1, folds: int = 5, evaluate_test: bool = False, batch_id: str | None = None,
                  on_progress: Callable[[str], None] | None = None) -> tuple[str, list[SymbolOutcome]]:
    """Evaluate `models` on each symbol; one DB transaction per symbol. Returns (batch_id, outcomes).
    A failing symbol is recorded and the rest continue."""
    batch = batch_id or str(uuid.uuid4())
    factories = model_factories(models)
    outcomes: list[SymbolOutcome] = []
    for symbol in symbols:
        spec = get_instrument(symbol)
        if on_progress:
            on_progress(f"{spec.symbol}: training {', '.join(factories)}")
        try:
            with factory.begin() as session:
                inst, bars = load_bars(session, spec.symbol)
                if len(bars) < MIN_BARS:
                    outcomes.append(SymbolOutcome(spec.symbol, "skipped", [], [],
                                                  f"only {len(bars)} stored bars (< {MIN_BARS})"))
                    continue
                result = evaluate_models(
                    bars, factories, horizon=horizon, feature_cfg=FeatureConfig(use_volume=spec.kind == "equity"),
                    n_folds=folds, evaluate_test=evaluate_test,
                    artifact_root=MODELS_ROOT / batch / spec.safe_name)
                ids = save_result(session, inst, bars, result, batch_id=batch)
            outcomes.append(SymbolOutcome(spec.symbol, "done", result.runs, ids))
        except Exception as exc:  # isolate per symbol; surfaced in the summary and job record
            log.exception("%s failed", spec.symbol)
            outcomes.append(SymbolOutcome(spec.symbol, "failed", [], [], f"{type(exc).__name__}: {exc}"))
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
    p.add_argument("--evaluate-test", action="store_true",
                   help="score the untouched test segment (do this once, after model choices are frozen)")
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
                                    evaluate_test=args.evaluate_test, on_progress=log.info)

    print(f"\nbatch {batch}")
    print(f"{'symbol':<12}{'model':<17}{'val MAE bp':>11}{'val RMSE bp':>12}{'dir acc %':>10}"
          f"{'cov80 %':>9}{'WF MAE bp':>10}{'test MAE bp':>12}{'secs':>7}")
    for o in outcomes:
        if o.status != "done":
            print(f"{o.symbol:<12}{o.status}: {o.message}")
            continue
        for run in o.runs:
            v, wf, t = run.metrics["validation"], run.metrics["walk_forward"]["mean"], run.metrics["test"]
            print(f"{o.symbol:<12}{run.model_name:<17}{_fmt(v['mae_bps']):>11}{_fmt(v['rmse_bps']):>12}"
                  f"{_fmt(v['directional_accuracy'], True):>10}{_fmt(v.get('coverage_80'), True):>9}"
                  f"{_fmt(wf['mae_bps']):>10}{_fmt(t['mae_bps'] if t else None):>12}{run.runtime_ms / 1000:7.1f}")
    print("\nMetrics are on next-session log returns (bp = basis points). Research estimates, "
          "not trading signals.")
    return 0 if all(o.status == "done" for o in outcomes) else 1


if __name__ == "__main__":
    sys.exit(main())
