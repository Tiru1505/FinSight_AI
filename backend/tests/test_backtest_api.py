"""Backtest API end to end on PostgreSQL with synthetic data."""

import warnings
from datetime import date

import pytest
from sqlalchemy import create_engine

with warnings.catch_warnings():
    warnings.simplefilter("ignore", DeprecationWarning)
    from fastapi.testclient import TestClient

from finsight.api.app import create_app
from finsight.forecasting.evaluate import evaluate_models
from finsight.forecasting.registry import model_factories
from finsight.forecasting.store import load_bars, save_result
from test_db import db_url, session_factory  # noqa: F401
from test_jobs import seed_bars

pytestmark = pytest.mark.db


@pytest.fixture
def client(db_url, session_factory):  # noqa: F811
    seed_bars(session_factory, "AAPL", n=1200)
    with session_factory.begin() as s:
        inst, bars = load_bars(s, "AAPL")
        res = evaluate_models(bars, model_factories(["historical_mean", "persistence"]))
        save_result(s, inst, bars, res)
    with TestClient(create_app(create_engine(db_url))) as c:
        yield c, res.boundaries


def test_post_runs_all_strategies_on_validation_only(client):
    c, b = client
    r = c.post("/api/v1/backtests", json={"symbol": "AAPL", "forecast_model": "historical_mean"})
    assert r.status_code == 201, r.text
    items = r.json()["items"]
    assert {i["strategy"] for i in items} == {"cash", "buy_and_hold", "sma_trend", "vol_target_realized",
                                              "vol_target_model", "model_direction"}
    vstart, tstart = date.fromisoformat(b["validation_start"]), date.fromisoformat(b["test_start"])
    for i in items:
        assert date.fromisoformat(i["period_start"]) >= vstart
        assert date.fromisoformat(i["period_end"]) < tstart  # never touches the sealed test segment
        assert i["period_label"] == "validation"
        assert "illustrative" in i["costs"]["note"]
    cash = next(i for i in items if i["strategy"] == "cash")
    assert cash["metrics"]["total_return"] == 0 and cash["metrics"]["trades"] == 0
    model = next(i for i in items if i["strategy"] == "vol_target_model")
    assert model["forecast_run_id"] and model["params"]["forecast_model"] == "historical_mean"


def test_list_detail_and_csv(client):
    c, _ = client
    c.post("/api/v1/backtests", json={"symbol": "AAPL", "forecast_model": "historical_mean"})
    items = c.get("/api/v1/backtests", params={"symbol": "AAPL"}).json()["items"]
    bh = next(i for i in items if i["strategy"] == "buy_and_hold")
    detail = c.get(f"/api/v1/backtests/{bh['id']}").json()
    assert len(detail["points"]) == detail["metrics"]["sessions"]
    assert all(p["cash"] >= -1e-6 and 0 <= p["weight"] <= 1 + 1e-9 for p in detail["points"])
    csv_resp = c.get(f"/api/v1/backtests/{bh['id']}/csv")
    assert csv_resp.status_code == 200 and csv_resp.headers["content-type"].startswith("text/csv")
    assert "not advice" in csv_resp.text.splitlines()[0]
    assert len(csv_resp.text.splitlines()) == len(detail["points"]) + 2


def test_errors(client):
    c, _ = client
    assert c.post("/api/v1/backtests", json={"symbol": "MSFT"}).json()["error"]["code"] == "missing_forecast"
    assert c.post("/api/v1/backtests", json={"symbol": "DOGE"}).json()["error"]["code"] == "unknown_symbol"
    assert c.post("/api/v1/backtests", json={"symbol": "AAPL", "target_vol": 5}).status_code == 422
    assert c.post("/api/v1/backtests", json={"symbol": "AAPL", "forecast_model": "gpt"}).status_code == 422
    assert c.get("/api/v1/backtests", params={"symbol": "MSFT"}).json()["items"] == []
    assert c.get("/api/v1/backtests/00000000-0000-0000-0000-000000000000").status_code == 404


def test_list_is_limited_to_the_symbol_even_for_multi_symbol_batches(client, session_factory):  # noqa: F811
    from finsight.backtesting.engine import BacktestConfig
    from finsight.backtesting.runner import backtest_symbol
    from finsight.backtesting.strategies import StrategyParams
    c, _ = client
    seed_bars(session_factory, "MSFT", n=1200)
    with session_factory.begin() as s:
        inst, bars = load_bars(s, "MSFT")
        save_result(s, inst, bars, evaluate_models(bars, model_factories(["historical_mean"])))
    with session_factory.begin() as s:  # one batch covering two symbols, like the CLI
        for sym in ("AAPL", "MSFT"):
            backtest_symbol(s, sym, "historical_mean", StrategyParams(), BacktestConfig(), "shared-batch-0000-0000-000000000000")
    items = c.get("/api/v1/backtests", params={"symbol": "AAPL"}).json()["items"]
    assert len(items) == 6 and {i["symbol"] for i in items} == {"AAPL"}
