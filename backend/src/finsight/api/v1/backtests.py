from __future__ import annotations

import csv
import io
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from finsight.api.deps import get_session, require_admin, require_api_key
from finsight.api.v1.schemas import (BacktestDetail, BacktestList, BacktestPointOut, BacktestRequest,
                                     BacktestSummary)
from finsight.backtesting.engine import BacktestConfig
from finsight.backtesting.runner import POINT_COLS, backtest_symbol
from finsight.backtesting.strategies import StrategyParams
from finsight.core.errors import ApiError
from finsight.db import queries
from finsight.db.models import BacktestPoint, BacktestRun, Instrument

router = APIRouter(prefix="/api/v1", tags=["backtests"], dependencies=[Depends(require_api_key)])
SessionDep = Annotated[Session, Depends(get_session)]
RunId = Annotated[str, Path(pattern=r"^[0-9a-f\-]{36}$")]


def _summary(run: BacktestRun, symbol: str) -> BacktestSummary:
    return BacktestSummary(
        id=run.id, batch_id=run.batch_id, symbol=symbol, strategy=run.strategy, forecast_run_id=run.forecast_run_id,
        period_start=run.period_start, period_end=run.period_end, period_label=run.period_label, params=run.params,
        costs=run.costs, config=run.config, metrics=run.metrics, notes=run.notes, code_version=run.code_version,
        created_at=run.created_at)


def _runs_for_batch(session: Session, batch_id: str, instrument_id: int, symbol: str) -> list[BacktestSummary]:
    # A CLI batch spans many symbols, so always filter by instrument as well.
    runs = session.scalars(select(BacktestRun).where(BacktestRun.batch_id == batch_id,
                                                     BacktestRun.instrument_id == instrument_id)
                           .order_by(BacktestRun.strategy)).all()
    return [_summary(r, symbol) for r in runs]


@router.post("/backtests", response_model=BacktestList, status_code=201, dependencies=[Depends(require_admin)],
             summary="Backtest all strategies on the validation period (fast; runs in the request)")
def create_backtest(session: SessionDep, body: BacktestRequest) -> BacktestList:
    inst = queries.get_instrument(session, body.symbol)
    if inst is None:
        raise ApiError(400, "unknown_symbol", f"Symbol {body.symbol!r} is not configured.")
    batch = str(uuid.uuid4())
    try:
        backtest_symbol(session, inst.symbol, body.forecast_model, StrategyParams(target_vol=body.target_vol),
                        BacktestConfig(rebalance_band=body.rebalance_band), batch)
    except ValueError as exc:
        session.rollback()
        raise ApiError(409, "missing_forecast", str(exc)) from exc
    session.commit()
    return BacktestList(items=_runs_for_batch(session, batch, inst.id, inst.symbol))


@router.get("/backtests", response_model=BacktestList, summary="Latest backtest batch for a symbol")
def list_backtests(
    session: SessionDep,
    symbol: Annotated[str, Query(min_length=1, max_length=32, pattern=r"^[\^A-Za-z0-9.\-]+$")],
) -> BacktestList:
    inst = queries.get_instrument(session, symbol)
    if inst is None:
        raise ApiError(404, "unknown_symbol", f"Symbol {symbol!r} is not configured.")
    latest = session.scalar(select(BacktestRun.batch_id).where(BacktestRun.instrument_id == inst.id)
                            .order_by(BacktestRun.created_at.desc()).limit(1))
    return BacktestList(items=_runs_for_batch(session, latest, inst.id, inst.symbol) if latest else [])


def _load(session: Session, run_id: str) -> tuple[BacktestRun, str, list[BacktestPoint]]:
    row = session.execute(select(BacktestRun, Instrument.symbol).join(Instrument, Instrument.id == BacktestRun.instrument_id)
                          .where(BacktestRun.id == run_id)).first()
    if row is None:
        raise ApiError(404, "not_found", f"Backtest {run_id} does not exist.")
    points = session.scalars(select(BacktestPoint).where(BacktestPoint.run_id == run_id)
                             .order_by(BacktestPoint.session_date)).all()
    return row[0], row[1], points


@router.get("/backtests/{run_id}", response_model=BacktestDetail, summary="One backtest with its equity curve")
def get_backtest(session: SessionDep, run_id: RunId) -> BacktestDetail:
    run, symbol, points = _load(session, run_id)
    return BacktestDetail(**_summary(run, symbol).model_dump(),
                          points=[BacktestPointOut.model_validate(p, from_attributes=True) for p in points])


@router.get("/backtests/{run_id}/csv", summary="Download a backtest's daily points as CSV")
def download_backtest(session: SessionDep, run_id: RunId) -> Response:
    run, symbol, points = _load(session, run_id)
    buf = io.StringIO()
    buf.write(f"# FinSight AI paper backtest; symbol={symbol}; strategy={run.strategy}; "
              f"period={run.period_label} {run.period_start}..{run.period_end}; costs illustrative; not advice\n")
    w = csv.writer(buf)
    w.writerow(POINT_COLS)
    for p in points:
        w.writerow([getattr(p, c) for c in POINT_COLS])
    name = f"backtest_{symbol.replace('^', 'IDX_')}_{run.strategy}_{run.period_start}.csv"
    return Response(buf.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})
