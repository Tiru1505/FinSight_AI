"""Run every strategy for a symbol over a forecast run's VALIDATION period and save results.

    finsight-backtest                              # all symbols, forecast model chronos2
    finsight-backtest --symbols AAPL --forecast-model xgboost_pooled --target-vol 0.12

The period is [validation_start, test_start) of the chosen forecast run, so no price, fill
or forecast from the sealed test segment is used. Paper trading only.
"""

from __future__ import annotations

import argparse
import logging
import sys
import uuid
from dataclasses import asdict

import pandas as pd
from sqlalchemy import insert, select
from sqlalchemy.orm import Session

from finsight.backtesting.engine import COSTS, BacktestConfig, run_backtest
from finsight.backtesting.metrics import performance
from finsight.backtesting.strategies import NEEDS_FORECAST, STRATEGIES, StrategyParams, model_bands
from finsight.data.symbols import STARTER_UNIVERSE, get_instrument
from finsight.db.models import BacktestPoint, BacktestRun, DailyBar, ForecastPrediction, ForecastRun, Instrument
from finsight.forecasting.store import code_version

log = logging.getLogger("finsight.backtest")
POINT_COLS = ["session_date", "equity", "cash", "shares", "weight", "close", "drawdown", "trade_shares",
              "trade_cost", "dividend_cash"]


def latest_forecast_run(session: Session, instrument_id: int, model: str) -> ForecastRun | None:
    return session.scalar(select(ForecastRun).where(ForecastRun.instrument_id == instrument_id,
                                                    ForecastRun.model_name == model)
                          .order_by(ForecastRun.created_at.desc()).limit(1))


def load_bars_full(session: Session, instrument_id: int) -> pd.DataFrame:
    rows = session.execute(select(DailyBar.session_date, DailyBar.open, DailyBar.close, DailyBar.adj_close,
                                  DailyBar.dividends).where(DailyBar.instrument_id == instrument_id)
                           .order_by(DailyBar.session_date)).all()
    df = pd.DataFrame(rows, columns=["session_date", "open", "close", "adj_close", "dividends"])
    df["dividends"] = df["dividends"].fillna(0.0)
    return df


def load_predictions(session: Session, run: ForecastRun) -> tuple[pd.DataFrame, pd.DataFrame]:
    rows = session.execute(select(ForecastPrediction.segment, ForecastPrediction.session_date,
                                  ForecastPrediction.target_date, ForecastPrediction.y_true,
                                  ForecastPrediction.y_pred, ForecastPrediction.q10, ForecastPrediction.q90)
                           .where(ForecastPrediction.run_id == run.id)).all()
    df = pd.DataFrame(rows, columns=["segment", "session_date", "target_date", "y_true", "y_pred", "q10", "q90"])
    vstart = pd.Timestamp(run.boundaries["validation_start"]).date()
    val = df[df["segment"] == "validation"].sort_values("session_date")
    cal = df[(df["segment"] == "walk_forward") & (df["target_date"] < vstart)].dropna(subset=["q10", "q90"])
    return val, cal


def backtest_symbol(session: Session, symbol: str, forecast_model: str, params: StrategyParams,
                    cfg: BacktestConfig, batch_id: str, strategies: list[str] | None = None,
                    extra: dict[str, tuple[pd.Series, dict]] | None = None) -> list[str]:
    """Run built-in strategies plus `extra` (name -> (precomputed target weights, params)),
    e.g. a trained RL policy, through the same engine and save them in one batch."""
    inst = session.scalar(select(Instrument).where(Instrument.symbol == symbol))
    run = latest_forecast_run(session, inst.id, forecast_model)
    if run is None:
        raise ValueError(f"{symbol}: no {forecast_model} forecast run; run finsight-forecast first")
    vstart = pd.Timestamp(run.boundaries["validation_start"]).date()
    tstart = pd.Timestamp(run.boundaries["test_start"]).date()
    bars = load_bars_full(session, inst.id)
    period_bars = bars[(bars["session_date"] >= vstart) & (bars["session_date"] < tstart)]
    period = period_bars["session_date"].tolist()
    val, cal = load_predictions(session, run)
    bands = model_bands(val, cal) if len(cal) else None
    costs = COSTS[inst.market]
    version = code_version()
    ids = []
    jobs = [(n, None) for n in (strategies or list(STRATEGIES))] + list((extra or {}).items())
    for name, precomputed in jobs:
        uses_forecast = name in NEEDS_FORECAST
        if uses_forecast and bands is None:
            log.warning("%s: skipping %s (no calibration rows)", symbol, name)
            continue
        if precomputed is not None:
            weights, extra_params = precomputed
            weights = weights.reindex(pd.Index(period, name="session_date"))
        else:
            extra_params = {}
            weights = STRATEGIES[name](bars, period, params=params, bands=bands)
        res = run_backtest(period_bars, weights, costs, cfg)
        metrics = performance(res.points, res.costs_paid, res.trades, res.dividends_received, cfg.initial_capital)
        metrics["signals_missing"] = res.signals_missing
        run_id = str(uuid.uuid4())
        session.add(BacktestRun(
            id=run_id, batch_id=batch_id, instrument_id=inst.id, strategy=name,
            forecast_run_id=run.id if uses_forecast else None, period_start=period[0], period_end=period[-1],
            period_label="validation",
            params=(extra_params if precomputed is not None else asdict(params))
            | ({"forecast_model": forecast_model, "intervals": "adaptive conformal 80%"} if uses_forecast else {}),
            costs=res.costs, config=res.config, metrics=metrics, notes=res.notes, code_version=version))
        session.flush()
        pts = res.points[POINT_COLS].copy()
        session.execute(insert(BacktestPoint), [r | {"run_id": run_id} for r in pts.to_dict("records")])
        ids.append(run_id)
    return ids


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--symbols", nargs="+")
    p.add_argument("--forecast-model", default="chronos2")
    p.add_argument("--target-vol", type=float, default=0.15)
    p.add_argument("--rebalance-band", type=float, default=0.05)
    p.add_argument("--strategies", nargs="+", choices=list(STRATEGIES))
    p.add_argument("--database-url")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    from finsight.db.session import make_engine, make_session_factory
    factory = make_session_factory(make_engine(args.database_url))
    symbols = [get_instrument(s).symbol for s in args.symbols] if args.symbols else [i.symbol for i in STARTER_UNIVERSE]
    params = StrategyParams(target_vol=args.target_vol)
    cfg = BacktestConfig(rebalance_band=args.rebalance_band)
    batch = str(uuid.uuid4())
    ok = True
    print(f"\nbatch {batch}  (validation period, paper trading, illustrative costs)")
    print(f"{'symbol':<12}{'strategy':<21}{'CAGR':>8}{'vol':>8}{'Sharpe':>8}{'maxDD':>8}{'expo':>7}{'trades':>7}{'costs%':>8}")
    for s in symbols:
        try:
            with factory.begin() as session:
                backtest_symbol(session, s, args.forecast_model, params, cfg, batch, args.strategies)
            with factory() as session:
                runs = session.scalars(select(BacktestRun).join(Instrument, Instrument.id == BacktestRun.instrument_id)
                                       .where(BacktestRun.batch_id == batch, Instrument.symbol == s)).all()
            for r in runs:
                m = r.metrics
                f = lambda v, pct=True: "   n/a" if v is None else (f"{v * 100:7.1f}%" if pct else f"{v:8.2f}")
                print(f"{s:<12}{r.strategy:<21}{f(m['cagr'])}{f(m['annual_volatility'])}{f(m['sharpe'], False)}"
                      f"{f(m['max_drawdown'])}{m['avg_exposure']:7.2f}{m['trades']:7d}{f(m['costs_pct_of_capital'])}")
        except Exception as exc:
            ok = False
            log.exception("%s failed", s)
            print(f"{s:<12}failed: {exc}")
    print("\nPast performance in a backtest does not establish future returns. Not financial advice.")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
