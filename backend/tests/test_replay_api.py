"""Replay API and the test-period audit flag (PostgreSQL). Chronos-2 is faked."""

import warnings
from datetime import date

import pytest
from sqlalchemy import create_engine

with warnings.catch_warnings():
    warnings.simplefilter("ignore", DeprecationWarning)
    from fastapi.testclient import TestClient

from finsight.api.app import create_app
from finsight.forecasting import chronos2 as c2
from finsight.forecasting.evaluate import evaluate_models
from finsight.forecasting.registry import model_factories
from finsight.forecasting.store import load_bars, save_result
from test_db import db_url, session_factory  # noqa: F401
from test_jobs import seed_bars
from test_replay import FakeChronos

pytestmark = pytest.mark.db


def _month(d: date) -> str:
    return f"{d.year}-{d.month:02d}"


@pytest.fixture
def setup(db_url, session_factory, monkeypatch):  # noqa: F811
    pipe = FakeChronos()
    monkeypatch.setattr(c2, "load_pipeline", lambda cfg: (pipe, "cpu"))
    seed_bars(session_factory, "AAPL", n=1500)
    with session_factory.begin() as s:
        inst, b = load_bars(s, "AAPL")
        res = evaluate_models(b, model_factories(["historical_mean"]))
        save_result(s, inst, b, res)
    with TestClient(create_app(create_engine(db_url))) as c:
        yield c, b, date.fromisoformat(res.boundaries["test_start"])


def test_replay_before_test_period(setup):
    c, b, _ = setup
    month = _month(b["session_date"].iloc[400])
    r = c.post("/api/v1/replays", json={"symbol": "AAPL", "month": month})
    assert r.status_code == 201, r.text
    body = r.json()
    assert {x["model"] for x in body["runs"]} == {"random_walk", "chronos2"}
    assert body["touches_test_period"] is False
    assert all(h["session_date"] <= body["cutoff"] for h in body["history"])
    assert all(p["session_date"] > body["cutoff"] for x in body["runs"] for p in x["points"])
    assert all(x["scores"]["sessions_scored"] > 0 for x in body["runs"])
    again = c.get("/api/v1/replays", params={"symbol": "AAPL", "month": month}).json()
    assert again["month"] == month and len(again["runs"]) == 2


def test_replay_inside_test_period_is_flagged(setup):
    c, b, test_start = setup
    late = c.post("/api/v1/replays", json={"symbol": "AAPL", "month": _month(b["session_date"].iloc[-1])}).json()
    assert late["touches_test_period"] is True
    assert late["test_period_start"] == str(test_start)


def test_replay_validation_errors(setup):
    c, b, _ = setup
    month = _month(b["session_date"].iloc[400])
    bad = c.post("/api/v1/replays", json={"symbol": "AAPL", "month": month, "cutoff": "2099-01-01"})
    assert bad.status_code == 400 and bad.json()["error"]["code"] == "invalid_replay"
    assert c.post("/api/v1/replays", json={"symbol": "AAPL", "month": "2024-13"}).status_code == 422
    assert c.post("/api/v1/replays", json={"symbol": "DOGE", "month": month}).json()["error"]["code"] == "unknown_symbol"
    assert c.get("/api/v1/replays", params={"symbol": "MSFT"}).json() is None
