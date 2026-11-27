from __future__ import annotations

import json
import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path, Query, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from finsight.api.deps import get_session, require_admin, require_api_key
from finsight.api.v1.schemas import (ForecastJobOut, ForecastJobRequest, ForecastRunDetail, ForecastRunList,
                                     ForecastRunSummary, PredictionOut)
from finsight.core.errors import ApiError
from finsight.db import queries
from finsight.db.models import ForecastJob, ForecastPrediction, ForecastRun, Instrument

router = APIRouter(prefix="/api/v1", tags=["forecasts"], dependencies=[Depends(require_api_key)])
SessionDep = Annotated[Session, Depends(get_session)]


def _summary(run: ForecastRun, symbol: str) -> dict:
    return dict(
        id=run.id, batch_id=run.batch_id, symbol=symbol, model_name=run.model_name,
        model_version=run.model_version, target=run.target, horizon=run.horizon,
        created_at=run.created_at, data_first_session=run.data_first_session,
        data_last_session=run.data_last_session, boundaries=run.boundaries,
        test_evaluated=run.test_evaluated, validation=run.metrics["validation"],
        walk_forward_mean=run.metrics["walk_forward"]["mean"], test=run.metrics.get("test"),
        runtime_ms=run.runtime_ms, code_version=run.code_version)


@router.get("/forecasts", response_model=ForecastRunList, summary="Forecast runs for a symbol")
def list_runs(
    session: SessionDep,
    symbol: Annotated[str, Query(min_length=1, max_length=32, pattern=r"^[\^A-Za-z0-9.\-]+$")],
    latest_per_model: bool = Query(True, description="Only the newest run of each model"),
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> ForecastRunList:
    inst = queries.get_instrument(session, symbol)
    if inst is None:
        raise ApiError(404, "unknown_symbol", f"Symbol {symbol!r} is not configured.")
    base = select(ForecastRun).where(ForecastRun.instrument_id == inst.id)
    if latest_per_model:
        stmt = (base.distinct(ForecastRun.model_name)
                .order_by(ForecastRun.model_name, ForecastRun.created_at.desc()))
    else:
        stmt = base.order_by(ForecastRun.created_at.desc(), ForecastRun.model_name)
    runs = list(session.scalars(stmt.limit(limit)))
    runs.sort(key=lambda r: r.created_at, reverse=True)
    # Runs are comparable only when they share target, splits and data window.
    keys = {(r.target, r.data_first_session, r.data_last_session, json.dumps(r.boundaries, sort_keys=True))
            for r in runs}
    return ForecastRunList(items=[ForecastRunSummary(**_summary(r, inst.symbol)) for r in runs],
                           comparable=len(keys) <= 1)


@router.get("/forecasts/{run_id}", response_model=ForecastRunDetail, summary="One run with predictions")
def get_run(
    session: SessionDep,
    run_id: Annotated[str, Path(pattern=r"^[0-9a-f\-]{36}$")],
    segment: Literal["walk_forward", "validation", "test"] | None = None,
) -> ForecastRunDetail:
    row = session.execute(select(ForecastRun, Instrument.symbol)
                          .join(Instrument, Instrument.id == ForecastRun.instrument_id)
                          .where(ForecastRun.id == run_id)).first()
    if row is None:
        raise ApiError(404, "not_found", f"Forecast run {run_id} does not exist.")
    run, symbol = row
    stmt = select(ForecastPrediction).where(ForecastPrediction.run_id == run_id)
    if segment:
        stmt = stmt.where(ForecastPrediction.segment == segment)
    preds = session.scalars(stmt.order_by(ForecastPrediction.session_date)).all()
    return ForecastRunDetail(
        **_summary(run, symbol), feature_config=run.feature_config, split_config=run.split_config,
        params=run.params, metrics=run.metrics, snapshot_ids=run.snapshot_ids, rows=run.rows,
        warmup_dropped=run.warmup_dropped, purged=run.purged, hardware=run.hardware,
        predictions=[PredictionOut.model_validate(p, from_attributes=True) for p in preds])


MAX_PENDING_JOBS = 5


@router.post("/forecasts", response_model=ForecastJobOut, status_code=202, dependencies=[Depends(require_admin)],
             summary="Queue a forecast evaluation job (runs in finsight-worker, not in this request)")
def create_job(session: SessionDep, body: ForecastJobRequest, response: Response) -> ForecastJobOut:
    symbols = []
    for raw in dict.fromkeys(body.symbols):
        inst = queries.get_instrument(session, raw)
        if inst is None:
            raise ApiError(400, "unknown_symbol", f"Symbol {raw!r} is not configured.")
        symbols.append(inst.symbol)
    pending = session.scalar(select(func.count()).select_from(ForecastJob)
                             .where(ForecastJob.status.in_(["queued", "running"])))
    if pending >= MAX_PENDING_JOBS:
        raise ApiError(429, "queue_full", f"{pending} jobs are already queued or running; try again later.")
    job = ForecastJob(id=str(uuid.uuid4()), status="queued", progress="waiting for a worker",
                      request={"symbols": symbols, "models": body.models, "horizon": body.horizon})
    session.add(job)
    session.commit()
    session.refresh(job)
    response.headers["Location"] = f"/api/v1/forecast-jobs/{job.id}"
    return ForecastJobOut.model_validate(job, from_attributes=True)


@router.get("/forecast-jobs/{job_id}", response_model=ForecastJobOut, summary="Status of a forecast job")
def get_job(session: SessionDep, job_id: Annotated[str, Path(pattern=r"^[0-9a-f\-]{36}$")]) -> ForecastJobOut:
    job = session.get(ForecastJob, job_id)
    if job is None:
        raise ApiError(404, "not_found", f"Forecast job {job_id} does not exist.")
    return ForecastJobOut.model_validate(job, from_attributes=True)
