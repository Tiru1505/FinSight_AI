from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from finsight.api.deps import get_session, require_admin, require_api_key
from finsight.api.v1.schemas import ReplayModelRun, ReplayOut, ReplayPointOut, ReplayRequest
from finsight.core.errors import ApiError
from finsight.db import queries
from finsight.db.models import DailyBar, ReplayPoint, ReplayRun
from finsight.forecasting.replay import REPLAY_MODELS, run_replay
from finsight.forecasting.replay_store import save_replay
from finsight.forecasting.store import load_bars

router = APIRouter(prefix="/api/v1", tags=["replays"], dependencies=[Depends(require_api_key)])
SessionDep = Annotated[Session, Depends(get_session)]
MONTH = r"^(19|20)\d{2}-(0[1-9]|1[0-2])$"
SYMBOL = r"^[\^A-Za-z0-9.\-]+$"


def _history(session: Session, instrument_id: int, cutoff, n: int = 60) -> list[dict]:
    rows = session.execute(select(DailyBar.session_date, DailyBar.adj_close)
                           .where(DailyBar.instrument_id == instrument_id, DailyBar.session_date <= cutoff)
                           .order_by(DailyBar.session_date.desc()).limit(n)).all()
    return [{"session_date": d, "adj_close": float(p)} for d, p in reversed(rows)]


def _out(session: Session, inst, runs: list[ReplayRun]) -> ReplayOut:
    first = runs[0]
    model_runs = []
    for r in runs:
        pts = session.scalars(select(ReplayPoint).where(ReplayPoint.run_id == r.id)
                              .order_by(ReplayPoint.session_date)).all()
        model_runs.append(ReplayModelRun(id=r.id, model=r.model_name, params=r.params, scores=r.scores,
                                         points=[ReplayPointOut.model_validate(p, from_attributes=True) for p in pts]))
    return ReplayOut(symbol=inst.symbol, month=first.month, cutoff=first.cutoff, cutoff_price=first.cutoff_price,
                     touches_test_period=any(r.touches_test_period for r in runs),
                     test_period_start=first.test_period_start,
                     history=_history(session, inst.id, first.cutoff), runs=model_runs)


@router.post("/replays", response_model=ReplayOut, status_code=201, dependencies=[Depends(require_admin)],
             summary="Forecast a month's daily path from a past cutoff and compare with what happened")
def create_replay(session: SessionDep, body: ReplayRequest) -> ReplayOut:
    """Runs in the request: one forecast per model (~0.2 s). The first Chronos-2 use in an API
    process also loads the cached weights (~10 s, once)."""
    inst = queries.get_instrument(session, body.symbol)
    if inst is None:
        raise ApiError(400, "unknown_symbol", f"Symbol {body.symbol!r} is not configured.")
    inst, bars = load_bars(session, inst.symbol)
    if bars.empty:
        raise ApiError(409, "no_data", f"No stored bars for {inst.symbol}.")
    try:
        res = run_replay(bars, inst.symbol, body.month, body.cutoff, tuple(body.models or REPLAY_MODELS))
    except ValueError as exc:
        raise ApiError(400, "invalid_replay", str(exc)) from exc
    ids = save_replay(session, inst, res)
    session.commit()
    runs = session.scalars(select(ReplayRun).where(ReplayRun.id.in_(ids)).order_by(ReplayRun.model_name)).all()
    return _out(session, inst, list(runs))


@router.get("/replays", response_model=ReplayOut | None, summary="Latest replay for a symbol (optionally a month)")
def latest_replay(
    session: SessionDep,
    symbol: Annotated[str, Query(min_length=1, max_length=32, pattern=SYMBOL)],
    month: Annotated[str | None, Query(pattern=MONTH)] = None,
) -> ReplayOut | None:
    inst = queries.get_instrument(session, symbol)
    if inst is None:
        raise ApiError(404, "unknown_symbol", f"Symbol {symbol!r} is not configured.")
    stmt = select(ReplayRun).where(ReplayRun.instrument_id == inst.id)
    if month:
        stmt = stmt.where(ReplayRun.month == month)
    latest = session.scalar(stmt.order_by(ReplayRun.created_at.desc()).limit(1))
    if latest is None:
        return None
    runs = session.scalars(select(ReplayRun).where(ReplayRun.instrument_id == inst.id,
                                                   ReplayRun.month == latest.month,
                                                   ReplayRun.cutoff == latest.cutoff,
                                                   ReplayRun.created_at == latest.created_at)
                           .order_by(ReplayRun.model_name)).all()
    return _out(session, inst, list(runs))
