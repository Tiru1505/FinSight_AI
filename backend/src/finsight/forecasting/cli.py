"""Run baseline forecasts on stored bars and save runs + predictions.

    finsight-forecast                         # all symbols, horizon 1, validation only
    finsight-forecast --symbols AAPL ^NSEI
    finsight-forecast --evaluate-test         # opens the sealed test set; only once models are frozen

Each invocation creates new runs (a batch); earlier runs are kept for comparison.
"""

from __future__ import annotations

import argparse
import logging
import sys

from finsight.data.symbols import STARTER_UNIVERSE, get_instrument
from finsight.db.session import make_engine, make_session_factory
from finsight.forecasting.baselines import BASELINES
from finsight.forecasting.evaluate import evaluate_models
from finsight.forecasting.features import FeatureConfig
from finsight.forecasting.store import load_bars, save_result

log = logging.getLogger("finsight.forecast")


def _fmt(v, pct=False):
    if v is None:
        return "   n/a"
    return f"{v * 100:6.1f}" if pct else f"{v:6.1f}"


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--symbols", nargs="+")
    p.add_argument("--horizon", type=int, default=1)
    p.add_argument("--folds", type=int, default=5)
    p.add_argument("--evaluate-test", action="store_true",
                   help="score the untouched test segment (do this once, after model choices are frozen)")
    p.add_argument("--database-url")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    try:
        instruments = [get_instrument(s) for s in args.symbols] if args.symbols else list(STARTER_UNIVERSE)
    except ValueError as exc:
        log.error("%s", exc)
        return 2
    if args.evaluate_test:
        log.warning("--evaluate-test: scoring the sealed test segment. Don't tune anything afterwards.")

    factory = make_session_factory(make_engine(args.database_url))
    ok = True
    print(f"\n{'symbol':<12}{'model':<17}{'val MAE bp':>11}{'val RMSE bp':>12}{'dir acc %':>10}"
          f"{'cov80 %':>9}{'WF MAE bp':>10}{'test MAE bp':>12}")
    for spec in instruments:
        with factory.begin() as session:
            inst, bars = load_bars(session, spec.symbol)
            if len(bars) < 400:
                ok = False
                print(f"{spec.symbol:<12}skipped: only {len(bars)} stored bars")
                continue
            cfg = FeatureConfig(use_volume=spec.kind == "equity")
            result = evaluate_models(bars, BASELINES, horizon=args.horizon, feature_cfg=cfg,
                                     n_folds=args.folds, evaluate_test=args.evaluate_test)
            save_result(session, inst, bars, result)
        for run in result.runs:
            v, wf, t = run.metrics["validation"], run.metrics["walk_forward"]["mean"], run.metrics["test"]
            print(f"{spec.symbol:<12}{run.model_name:<17}{_fmt(v['mae_bps']):>11}{_fmt(v['rmse_bps']):>12}"
                  f"{_fmt(v['directional_accuracy'], True):>10}{_fmt(v.get('coverage_80'), True):>9}"
                  f"{_fmt(wf['mae_bps']):>10}{_fmt(t['mae_bps'] if t else None):>12}")
    print("\nMetrics are on next-session log returns (bp = basis points). Research estimates, "
          "not trading signals.")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
