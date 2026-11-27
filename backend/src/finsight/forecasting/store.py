"""Load bars for modelling and persist evaluation results."""

from __future__ import annotations

import math
import os
import subprocess
import uuid

import pandas as pd
from sqlalchemy import insert, select
from sqlalchemy.orm import Session

from finsight.core.config import REPO_ROOT
from finsight.db.models import DailyBar, ForecastPrediction, ForecastRun, Instrument
from finsight.forecasting.evaluate import EvaluationResult


def load_bars(session: Session, symbol: str) -> tuple[Instrument, pd.DataFrame]:
    inst = session.scalar(select(Instrument).where(Instrument.symbol == symbol))
    if inst is None:
        raise ValueError(f"unknown symbol {symbol}")
    rows = session.execute(
        select(DailyBar.session_date, DailyBar.open, DailyBar.high, DailyBar.low, DailyBar.close,
               DailyBar.adj_close, DailyBar.volume, DailyBar.dividends, DailyBar.snapshot_id)
        .where(DailyBar.instrument_id == inst.id).order_by(DailyBar.session_date)).all()
    bars = pd.DataFrame(rows, columns=["session_date", "open", "high", "low", "close", "adj_close",
                                       "volume", "dividends", "snapshot_id"])
    bars["dividends"] = bars["dividends"].fillna(0.0)
    return inst, bars


def code_version() -> str:
    if os.environ.get("FINSIGHT_CODE_VERSION"):  # set at image build time; containers have no .git
        return os.environ["FINSIGHT_CODE_VERSION"]
    try:
        sha = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=REPO_ROOT,
                             capture_output=True, text=True, timeout=5, check=True).stdout.strip()
        dirty = subprocess.run(["git", "status", "--porcelain"], cwd=REPO_ROOT,
                               capture_output=True, text=True, timeout=5, check=True).stdout.strip()
        return f"{sha}{'-dirty' if dirty else ''}"
    except Exception:
        return "unknown"


def _clean(v):
    if v is None:
        return None
    if isinstance(v, float) and math.isnan(v):
        return None
    return v


def save_result(session: Session, inst: Instrument, bars: pd.DataFrame, result: EvaluationResult,
                batch_id: str | None = None) -> list[str]:
    batch = batch_id or str(uuid.uuid4())
    version = code_version()
    snapshot_ids = sorted({int(s) for s in bars["snapshot_id"].unique()})
    ids = []
    for run in result.runs:
        run_id = str(uuid.uuid4())
        session.add(ForecastRun(
            id=run_id, batch_id=batch, instrument_id=inst.id, model_name=run.model_name,
            model_version=run.model_version, target=result.target, horizon=result.horizon,
            feature_version=result.feature_config["version"], feature_config=result.feature_config,
            split_config=result.split_config, boundaries=result.boundaries, snapshot_ids=snapshot_ids,
            data_first_session=result.first_session, data_last_session=result.last_session,
            rows=result.rows, warmup_dropped=result.warmup_dropped, purged=result.purged,
            test_evaluated=result.test_evaluated, params=run.params | {"artifacts": run.artifacts},
            metrics=run.metrics,
            runtime_ms=run.runtime_ms, hardware=result.hardware, code_version=version))
        session.flush()
        records = [{k: _clean(v) for k, v in r.items()} | {"run_id": run_id}
                   for r in run.predictions.astype(object).to_dict("records")]
        for rec in records:
            rec["fold"] = None if rec["fold"] is None else int(rec["fold"])
        session.execute(insert(ForecastPrediction), records)
        ids.append(run_id)
    return ids
