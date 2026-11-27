"""Persist forecast replays and drive them from the CLI.

    finsight-replay --symbols ^GSPC --month 2024-03                 # one month
    finsight-replay --symbols ^GSPC --month 2024-03 --cutoff 2024-02-15
    finsight-replay --year 2024                                     # every month, all symbols

Replays whose forecast window overlaps the sealed test segment are flagged
`touches_test_period` (an audit trail). They must not be used to tune models.
"""

from __future__ import annotations

import argparse
import logging
import sys
import uuid
from datetime import date

import pandas as pd
from sqlalchemy import insert, select
from sqlalchemy.orm import Session

from finsight.data.symbols import STARTER_UNIVERSE, get_instrument
from finsight.db.models import ForecastRun, Instrument, ReplayPoint, ReplayRun
from finsight.forecasting.replay import REPLAY_MODELS, ReplayResult, replay_year, run_replay
from finsight.forecasting.store import code_version, load_bars

log = logging.getLogger("finsight.replay")


def current_test_start(session: Session, instrument_id: int) -> date | None:
    """Test-segment start of the newest forecast run for this instrument (None if no runs)."""
    run = session.scalar(select(ForecastRun).where(ForecastRun.instrument_id == instrument_id)
                         .order_by(ForecastRun.created_at.desc()).limit(1))
    return pd.Timestamp(run.boundaries["test_start"]).date() if run else None


def save_replay(session: Session, inst: Instrument, res: ReplayResult) -> list[str]:
    test_start = current_test_start(session, inst.id)
    touches = test_start is not None and res.future_dates[-1] >= test_start
    version = code_version()
    ids = []
    for path in res.paths:
        run_id = str(uuid.uuid4())
        session.add(ReplayRun(
            id=run_id, instrument_id=inst.id, model_name=path.model, month=res.month, cutoff=res.cutoff,
            cutoff_price=res.cutoff_price, horizon_end=res.future_dates[-1], params=path.params,
            scores=res.scores.get(path.model), touches_test_period=touches, test_period_start=test_start,
            code_version=version))
        session.flush()
        session.execute(insert(ReplayPoint), [
            {"run_id": run_id, "session_date": d, "q10": float(path.quantiles[0.1][i]),
             "q50": float(path.quantiles[0.5][i]), "q90": float(path.quantiles[0.9][i]),
             "actual": float(res.actual.loc[d]) if d in res.actual.index else None}
            for i, d in enumerate(res.future_dates)])
        ids.append(run_id)
    if touches:
        log.warning("%s %s: forecast window overlaps the sealed test period (from %s); recorded as such",
                    inst.symbol, res.month, test_start)
    return ids


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--symbols", nargs="+")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--month", help="YYYY-MM")
    g.add_argument("--year", type=int, help="replay and store every month of this year, then summarise")
    p.add_argument("--cutoff", type=date.fromisoformat, help="default: last session before the month")
    p.add_argument("--models", nargs="+", choices=REPLAY_MODELS, default=list(REPLAY_MODELS))
    p.add_argument("--database-url")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    from finsight.db.session import make_engine, make_session_factory
    factory = make_session_factory(make_engine(args.database_url))
    symbols = [get_instrument(s).symbol for s in args.symbols] if args.symbols else [i.symbol for i in STARTER_UNIVERSE]
    pct = lambda v: f"{v * 100:+6.1f}%"

    if args.year:
        print(f"\nReplays for every month of {args.year} (cutoff = last session before each month)")
        print(f"{'symbol':<12}{'model':<12}{'month-end in 80%':>17}{'avg path cov':>13}{'median err':>11}{'direction':>10}")
        for s in symbols:
            with factory.begin() as session:
                inst, bars = load_bars(session, s)
                out = replay_year(bars, s, args.year, tuple(args.models),
                                  on_result=lambda res: save_replay(session, inst, res))
            for model, sm in out["summary"].items():
                print(f"{s:<12}{model:<12}{sm['month_end_in_80']:>8}/{sm['months']:<8}{sm['avg_path_coverage_80'] * 100:>12.0f}%"
                      f"{sm['median_abs_error_pct'] * 100:>10.1f}%{sm['direction_correct']:>6}/{sm['direction_n']}")
        print("\nA calibrated 80% range should contain about 8 of every 10 month-ends.")
        return 0

    for s in symbols:
        with factory.begin() as session:
            inst, bars = load_bars(session, s)
            res = run_replay(bars, s, args.month, args.cutoff, tuple(args.models))
            save_replay(session, inst, res)
        print(f"\n{s} {args.month}: cutoff {res.cutoff} (price {res.cutoff_price:.2f}), {len(res.future_dates)} sessions ahead")
        for model, sc in res.scores.items():
            if not sc:
                print(f"  {model:<12} no actual prices yet")
                continue
            print(f"  {model:<12} median {pct(sc['median_forecast_return'])}  80% range {pct(sc['range_80'][0])}..{pct(sc['range_80'][1])}"
                  f"  actual {pct(sc['actual_return'])}  percentile {sc['month_end_percentile']:.2f}"
                  f"  path in range {sc['path_coverage_80'] * 100:.0f}%")
    return 0


if __name__ == "__main__":
    sys.exit(main())
