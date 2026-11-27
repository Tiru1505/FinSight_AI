import warnings
from datetime import date

import pytest
from sqlalchemy import create_engine

with warnings.catch_warnings():
    warnings.simplefilter("ignore", DeprecationWarning)
    from fastapi.testclient import TestClient

from finsight.api.app import create_app
from finsight.data.process import process_snapshot
from finsight.db.importer import import_snapshot
from snapshot_helpers import write_snapshot
from test_db import db_url, session_factory  # noqa: F401  (pytest fixtures)


def _assert_error(resp, status, code):
    assert resp.status_code == status, resp.text
    body = resp.json()
    assert set(body) == {"error"}
    assert body["error"]["code"] == code
    assert body["error"]["message"]
    assert body["error"]["request_id"] == resp.headers["X-Request-ID"]


# ---- no database needed ----------------------------------------------------

@pytest.fixture
def offline_client():
    engine = create_engine("postgresql+psycopg://x:y@127.0.0.1:1/none",
                           connect_args={"connect_timeout": 2})
    with TestClient(create_app(engine)) as client:
        yield client


def test_health_is_up_without_database(offline_client):
    assert offline_client.get("/health").json() == {"status": "ok"}


def test_ready_reports_database_down(offline_client):
    r = offline_client.get("/ready")
    assert r.status_code == 503
    assert r.json()["status"] == "not_ready"
    assert r.json()["checks"]["database"].startswith("unavailable")


def test_data_routes_return_503_error_schema_when_database_down(offline_client):
    _assert_error(offline_client.get("/api/v1/instruments"), 503, "database_unavailable")


def test_validation_errors_use_error_schema(offline_client):
    r = offline_client.get("/api/v1/market-data/AAPL?limit=0")
    _assert_error(r, 422, "validation_error")
    assert r.json()["error"]["details"]["issues"][0]["location"] == ["query", "limit"]
    _assert_error(offline_client.get("/api/v1/market-data/AAPL?limit=999999"), 422, "validation_error")
    _assert_error(offline_client.get("/api/v1/market-data/AAPL?start=not-a-date"), 422, "validation_error")
    _assert_error(offline_client.get("/api/v1/market-data/DROP%20TABLE"), 422, "validation_error")


def test_unknown_route_uses_error_schema(offline_client):
    _assert_error(offline_client.get("/api/v1/nope"), 404, "not_found")


def test_openapi_lists_versioned_routes(offline_client):
    paths = offline_client.get("/openapi.json").json()["paths"]
    assert {"/health", "/ready", "/api/v1/instruments", "/api/v1/market-data/{symbol}"} <= set(paths)


def test_api_key_boundary(offline_client, monkeypatch):
    monkeypatch.setenv("FINSIGHT_API_KEY", "local-test-key")
    _assert_error(offline_client.get("/api/v1/instruments"), 401, "unauthorized")
    _assert_error(offline_client.get("/api/v1/instruments", headers={"X-API-Key": "wrong"}), 401, "unauthorized")
    # correct key gets past auth (then fails on the offline DB, proving auth ran first)
    _assert_error(offline_client.get("/api/v1/instruments", headers={"X-API-Key": "local-test-key"}),
                  503, "database_unavailable")
    assert offline_client.get("/health").status_code == 200  # ops routes stay open


# ---- with PostgreSQL ---------------------------------------------------------

@pytest.fixture
def client(db_url, session_factory, tmp_path):  # noqa: F811
    for symbol in ("AAPL", "^NSEI"):
        processed = process_snapshot(write_snapshot(tmp_path, symbol), tmp_path)
        with session_factory.begin() as s:
            import_snapshot(s, processed)
    with TestClient(create_app(create_engine(db_url))) as c:
        yield c


@pytest.mark.db
def test_ready_when_migrated(client):
    assert client.get("/ready").json() == {"status": "ready",
                                            "checks": {"database": "ok", "migrations": "ok"}}


@pytest.mark.db
def test_instruments_include_coverage_and_freshness(client):
    items = {i["symbol"]: i for i in client.get("/api/v1/instruments").json()["items"]}
    assert len(items) == 8
    assert items["AAPL"]["coverage"] == {"bar_count": 30, "first_session": "2024-01-02",
                                         "last_session": "2024-02-12"}
    assert items["AAPL"]["freshness"]["provider"] == "fake_provider"
    assert items["MSFT"]["coverage"]["bar_count"] == 0  # configured but no data: explicit, not faked
    assert items["MSFT"]["freshness"]["last_session"] is None
    india = client.get("/api/v1/instruments", params={"market": "india"}).json()["items"]
    assert {i["market"] for i in india} == {"india"}


@pytest.mark.db
def test_market_data_returns_sorted_bars_with_provenance(client):
    body = client.get("/api/v1/market-data/AAPL").json()
    dates = [b["session_date"] for b in body["bars"]]
    assert dates == sorted(dates) and len(dates) == 30
    assert body["snapshots"][0]["provider"] == "fake_provider"
    assert {b["snapshot_id"] for b in body["bars"]} == {body["snapshots"][0]["id"]}
    assert set(body["price_views"]) == {"raw", "adjusted"}
    assert body["page"] == {"limit": 2000, "returned": 30, "has_more": False, "next_start": None}


@pytest.mark.db
def test_pagination_walks_all_bars_without_overlap(client):
    seen, start = [], None
    for _ in range(10):
        params = {"limit": 7} | ({"start": start} if start else {})
        page = client.get("/api/v1/market-data/AAPL", params=params).json()
        seen += [b["session_date"] for b in page["bars"]]
        if not page["page"]["has_more"]:
            break
        start = page["page"]["next_start"]
    assert len(seen) == 30 and len(set(seen)) == 30


@pytest.mark.db
def test_date_filters_are_inclusive(client):
    bars = client.get("/api/v1/market-data/AAPL",
                      params={"start": "2024-01-03", "end": "2024-01-05"}).json()["bars"]
    assert [b["session_date"] for b in bars] == ["2024-01-03", "2024-01-04", "2024-01-05"]


@pytest.mark.db
def test_index_symbol_with_caret_and_case_insensitivity(client):
    assert client.get("/api/v1/market-data/%5Ensei").json()["instrument"]["symbol"] == "^NSEI"


@pytest.mark.db
def test_unknown_symbol_and_bad_range(client):
    _assert_error(client.get("/api/v1/market-data/DOGE"), 404, "unknown_symbol")
    _assert_error(client.get("/api/v1/market-data/AAPL", params={"start": "2024-02-01", "end": "2024-01-01"}),
                  400, "invalid_range")


@pytest.mark.db
def test_configured_symbol_without_data_returns_empty_list(client):
    body = client.get("/api/v1/market-data/MSFT").json()
    assert body["bars"] == [] and body["snapshots"] == []


# ---- forecasts (Phase 4) -------------------------------------------------------------

@pytest.fixture
def forecast_client(db_url, session_factory):  # noqa: F811
    from test_forecasting import synthetic_bars
    from finsight.data.symbols import STARTER_UNIVERSE
    from finsight.db.importer import ensure_instruments
    from finsight.db.models import DailyBar, DataSnapshot
    from finsight.forecasting.baselines import BASELINES
    from finsight.forecasting.evaluate import evaluate_models
    from finsight.forecasting.store import load_bars, save_result
    from sqlalchemy import insert as sa_insert
    from datetime import datetime, timezone

    bars = synthetic_bars()
    with session_factory.begin() as s:
        ids = ensure_instruments(s)
        snap = DataSnapshot(instrument_id=ids["AAPL"], provider="synthetic_test", raw_path="n/a",
                            raw_sha256="0" * 64, processed_path="n/a", processed_content_hash="0" * 64,
                            transform_version="t", requested_start=date(2020, 1, 1),
                            requested_end_exclusive=date(2023, 1, 1), first_session=None,
                            last_session=None, row_count=len(bars),
                            downloaded_at=datetime(2023, 1, 1, tzinfo=timezone.utc), manifest={})
        s.add(snap)
        s.flush()
        s.execute(sa_insert(DailyBar), [
            {"instrument_id": ids["AAPL"], "snapshot_id": snap.id, "session_date": r.session_date,
             "open": r.open, "high": r.high, "low": r.low, "close": r.close, "adj_close": r.adj_close,
             "volume": int(r.volume)} for r in bars.itertuples()])
        inst, stored = load_bars(s, "AAPL")
        result = evaluate_models(stored, BASELINES)
        run_ids = save_result(s, inst, stored, result)
    with TestClient(create_app(create_engine(db_url))) as c:
        yield c, run_ids


@pytest.mark.db
def test_forecast_runs_listed_with_metrics(forecast_client):
    client, run_ids = forecast_client
    body = client.get("/api/v1/forecasts", params={"symbol": "AAPL"}).json()
    assert {r["id"] for r in body["items"]} == set(run_ids)
    assert {r["model_name"] for r in body["items"]} == {"persistence", "historical_mean"}
    for r in body["items"]:
        assert r["test_evaluated"] is False and r["test"] is None
        assert r["validation"]["n"] > 0 and "coverage_80" in r["validation"]
    assert "not profitability" in body["label"]


@pytest.mark.db
def test_forecast_run_detail_and_segment_filter(forecast_client):
    client, run_ids = forecast_client
    full = client.get(f"/api/v1/forecasts/{run_ids[0]}").json()
    segs = {p["segment"] for p in full["predictions"]}
    assert segs == {"walk_forward", "validation"}  # test sealed
    val = client.get(f"/api/v1/forecasts/{run_ids[0]}", params={"segment": "validation"}).json()
    assert {p["segment"] for p in val["predictions"]} == {"validation"}
    assert all(p["target_date"] > p["session_date"] for p in val["predictions"])
    assert full["snapshot_ids"] and full["hardware"]["device"] == "cpu"


@pytest.mark.db
def test_forecast_errors(forecast_client):
    client, _ = forecast_client
    _assert_error(client.get("/api/v1/forecasts/00000000-0000-0000-0000-000000000000"), 404, "not_found")
    _assert_error(client.get("/api/v1/forecasts", params={"symbol": "DOGE"}), 404, "unknown_symbol")
    _assert_error(client.get("/api/v1/forecasts/not-a-uuid"), 422, "validation_error")
    assert client.get("/api/v1/forecasts", params={"symbol": "MSFT"}).json()["items"] == []


@pytest.mark.db
def test_latest_run_per_model_across_batches(forecast_client, session_factory):  # noqa: F811
    from finsight.forecasting.baselines import BASELINES
    from finsight.forecasting.evaluate import evaluate_models
    from finsight.forecasting.store import load_bars, save_result
    client, first_ids = forecast_client
    with session_factory.begin() as s:
        inst, bars = load_bars(s, "AAPL")
        newer = save_result(s, inst, bars, evaluate_models(bars, {"persistence": BASELINES["persistence"]}))
    body = client.get("/api/v1/forecasts", params={"symbol": "AAPL"}).json()
    by_model = {r["model_name"]: r["id"] for r in body["items"]}
    assert by_model["persistence"] == newer[0]  # newest persistence run
    assert by_model["historical_mean"] in first_ids  # older batch still shown for the other model
    assert body["comparable"] is True
    all_runs = client.get("/api/v1/forecasts", params={"symbol": "AAPL", "latest_per_model": False}).json()
    assert len(all_runs["items"]) == 3
