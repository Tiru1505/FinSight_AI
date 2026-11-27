"""Forecast job queue: POST validation, worker execution, stale-job recovery. Needs PostgreSQL."""

import warnings
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine, insert, select

with warnings.catch_warnings():
    warnings.simplefilter("ignore", DeprecationWarning)
    from fastapi.testclient import TestClient

from finsight.api.app import create_app
from finsight.db.importer import ensure_instruments
from finsight.db.models import DailyBar, DataSnapshot, ForecastJob, ForecastRun
from finsight.forecasting import worker
from test_db import db_url, session_factory  # noqa: F401
from test_forecasting import synthetic_bars

pytestmark = pytest.mark.db


def seed_bars(factory, symbol="AAPL", n=700):
    bars = synthetic_bars(n)
    with factory.begin() as s:
        ids = ensure_instruments(s)
        snap = DataSnapshot(instrument_id=ids[symbol], provider="synthetic_test", raw_path="n/a",
                            raw_sha256="1" * 64, processed_path="n/a", processed_content_hash="1" * 64,
                            transform_version="t", requested_start=date(2020, 1, 1),
                            requested_end_exclusive=date(2023, 1, 1), first_session=None, last_session=None,
                            row_count=n, downloaded_at=datetime(2023, 1, 1, tzinfo=timezone.utc), manifest={})
        s.add(snap)
        s.flush()
        s.execute(insert(DailyBar), [
            {"instrument_id": ids[symbol], "snapshot_id": snap.id, "session_date": r.session_date,
             "open": r.open, "high": r.high, "low": r.low, "close": r.close, "adj_close": r.adj_close,
             "volume": int(r.volume)} for r in bars.itertuples()])


@pytest.fixture
def client(db_url, session_factory):  # noqa: F811
    seed_bars(session_factory)
    with TestClient(create_app(create_engine(db_url))) as c:
        yield c


def _post(client, **body):
    return client.post("/api/v1/forecasts", json={"symbols": ["AAPL"], "models": ["persistence"]} | body)


def test_post_queues_job_without_running_it(client, session_factory):  # noqa: F811
    r = _post(client)
    assert r.status_code == 202
    job = r.json()
    assert job["status"] == "queued" and job["batch_id"] is None
    assert r.headers["Location"] == f"/api/v1/forecast-jobs/{job['id']}"
    with session_factory() as s:
        assert s.scalar(select(ForecastRun).limit(1)) is None  # nothing trained in the request


@pytest.mark.parametrize("body,status,code", [
    ({"symbols": ["DOGE"]}, 400, "unknown_symbol"),
    ({"models": ["gpt"]}, 422, "validation_error"),
    ({"horizon": 9}, 422, "validation_error"),
    ({"symbols": []}, 422, "validation_error"),
    ({"evaluate_test": True, "symbols": ["AAPL"]}, 202, None),  # unknown field ignored, test stays sealed
])
def test_post_validation(client, body, status, code):
    r = _post(client, **body)
    assert r.status_code == status, r.text
    if code:
        assert r.json()["error"]["code"] == code


def test_queue_limit(client):
    for _ in range(5):
        assert _post(client).status_code == 202
    r = _post(client)
    assert r.status_code == 429 and r.json()["error"]["code"] == "queue_full"


def test_worker_runs_job_and_links_runs(client, session_factory):  # noqa: F811
    job_id = _post(client, models=["persistence", "historical_mean"]).json()["id"]
    assert worker.run(session_factory, once=True) == 1
    job = client.get(f"/api/v1/forecast-jobs/{job_id}").json()
    assert job["status"] == "succeeded", job
    assert job["batch_id"] == job_id and job["finished_at"] and job["progress"] == "finished"
    assert len(job["result"]["AAPL"]["run_ids"]) == 2
    runs = client.get("/api/v1/forecasts", params={"symbol": "AAPL"}).json()["items"]
    assert {r["batch_id"] for r in runs} == {job_id}
    assert all(r["test_evaluated"] is False for r in runs)


def test_worker_records_failure_for_symbol_without_data(client, session_factory):  # noqa: F811
    job_id = _post(client, symbols=["MSFT"]).json()["id"]  # configured, but no bars stored
    worker.run(session_factory, once=True)
    job = client.get(f"/api/v1/forecast-jobs/{job_id}").json()
    assert job["status"] == "failed"
    assert "MSFT" in job["error"] and job["result"]["MSFT"]["status"] == "skipped"


def test_worker_with_empty_queue_does_nothing(session_factory):  # noqa: F811
    assert worker.run(session_factory, once=True) == 0


def test_stale_running_jobs_are_failed(session_factory):  # noqa: F811
    with session_factory.begin() as s:
        s.add(ForecastJob(id="00000000-0000-0000-0000-00000000000a", status="running", request={},
                          started_at=datetime.now(timezone.utc) - timedelta(hours=3)))
    assert worker.fail_stale_jobs(session_factory) == 1
    with session_factory() as s:
        assert s.get(ForecastJob, "00000000-0000-0000-0000-00000000000a").status == "failed"


def test_unknown_job_404(client):
    r = client.get("/api/v1/forecast-jobs/00000000-0000-0000-0000-000000000000")
    assert r.status_code == 404
