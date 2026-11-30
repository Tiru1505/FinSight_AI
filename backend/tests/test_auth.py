"""Phase 10: password hashing, sessions, roles, CSRF origin check, rate limiting."""

import warnings
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine, select, update

with warnings.catch_warnings():
    warnings.simplefilter("ignore", DeprecationWarning)
    from fastapi.testclient import TestClient

from finsight.api.app import create_app
from finsight.api.v1.auth import reset_rate_limits
from finsight.core.security import check_password_policy, hash_password, token_hash, verify_password
from finsight.db.models import User, UserSession
from test_db import db_url, session_factory  # noqa: F401

ADMIN_PW = "correct horse battery staple"  # test-only credentials for the throwaway test database
VIEWER_PW = "another long test password"


# ---- pure functions -------------------------------------------------------------------------

def test_password_hash_roundtrip_and_salting():
    h1, h2 = hash_password("a long enough password"), hash_password("a long enough password")
    assert h1 != h2 and h1.startswith("scrypt$")
    assert verify_password("a long enough password", h1) and not verify_password("wrong password!!", h1)
    assert not verify_password("x", "garbage")


def test_password_policy():
    with pytest.raises(ValueError):
        check_password_policy("short")
    with pytest.raises(ValueError):
        check_password_policy(" leading space pw")
    check_password_policy("twelve chars")


# ---- API -----------------------------------------------------------------------------------------

@pytest.fixture
def app_client(db_url, session_factory, monkeypatch):  # noqa: F811
    monkeypatch.setenv("FINSIGHT_AUTH", "required")
    reset_rate_limits()
    with session_factory.begin() as s:
        s.add_all([User(email="admin@test.local", password_hash=hash_password(ADMIN_PW), role="admin", is_active=True),
                   User(email="viewer@test.local", password_hash=hash_password(VIEWER_PW), role="viewer", is_active=True)])
    with TestClient(create_app(create_engine(db_url))) as c:
        yield c


def _login(c, email, pw):
    return c.post("/api/v1/auth/login", json={"email": email, "password": pw})


def test_everything_needs_sign_in_except_health(app_client):
    c = app_client
    assert c.get("/health").status_code == 200
    r = c.get("/api/v1/instruments")
    assert r.status_code == 401 and r.json()["error"]["code"] == "unauthorized"
    assert c.get("/api/v1/auth/me").json() == {"auth": "required", "google_url": None, "user": None}


def test_login_sets_secure_cookie_and_me_works(app_client):
    c = app_client
    r = _login(c, "Admin@Test.Local", ADMIN_PW)  # email is case-insensitive
    assert r.status_code == 200 and r.json()["role"] == "admin"
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie
    assert c.get("/api/v1/auth/me").json()["user"]["email"] == "admin@test.local"
    assert c.get("/api/v1/instruments").status_code == 200


def test_session_token_is_stored_only_as_hash(app_client, session_factory):  # noqa: F811
    c = app_client
    _login(c, "admin@test.local", ADMIN_PW)
    token = c.cookies.get("finsight_session")
    with session_factory() as s:
        hashes = s.scalars(select(UserSession.token_hash)).all()
    assert token not in hashes and token_hash(token) in hashes


def test_wrong_password_same_message_as_unknown_user(app_client):
    c = app_client
    a = _login(c, "admin@test.local", "definitely wrong pw")
    b = _login(c, "nobody@test.local", "definitely wrong pw")
    assert a.status_code == b.status_code == 401
    assert a.json()["error"]["message"] == b.json()["error"]["message"]


def test_viewer_can_read_but_not_run_admin_actions(app_client):
    c = app_client
    _login(c, "viewer@test.local", VIEWER_PW)
    assert c.get("/api/v1/instruments").status_code == 200
    for method, url, kw in [("post", "/api/v1/forecasts", {"json": {"symbols": ["AAPL"]}}),
                            ("post", "/api/v1/backtests", {"json": {"symbol": "AAPL"}}),
                            ("post", "/api/v1/replays", {"json": {"symbol": "AAPL", "month": "2023-03"}}),
                            ("delete", "/api/v1/documents/x", {})]:
        r = getattr(c, method)(url, **kw)
        assert r.status_code == 403 and r.json()["error"]["code"] == "forbidden", url


def test_logout_ends_session(app_client):
    c = app_client
    _login(c, "admin@test.local", ADMIN_PW)
    assert c.post("/api/v1/auth/logout").json() == {"signed_out": True}
    assert c.get("/api/v1/instruments").status_code == 401


def test_expired_session_and_disabled_user_rejected(app_client, session_factory):  # noqa: F811
    c = app_client
    _login(c, "admin@test.local", ADMIN_PW)
    with session_factory.begin() as s:
        s.execute(update(UserSession).values(expires_at=datetime.now(timezone.utc) - timedelta(minutes=1)))
    assert c.get("/api/v1/instruments").status_code == 401
    _login(c, "viewer@test.local", VIEWER_PW)
    with session_factory.begin() as s:
        s.execute(update(User).where(User.email == "viewer@test.local").values(is_active=False))
    assert c.get("/api/v1/instruments").status_code == 401


def test_cross_site_post_blocked(app_client):
    c = app_client
    _login(c, "admin@test.local", ADMIN_PW)
    evil = c.post("/api/v1/backtests", json={"symbol": "AAPL"}, headers={"Origin": "https://evil.example"})
    assert evil.status_code == 403
    ok = c.post("/api/v1/backtests", json={"symbol": "DOGE"}, headers={"Origin": "http://127.0.0.1:5173"})
    assert ok.status_code == 400  # passed the origin check, then failed validation on the symbol


def test_failed_logins_are_rate_limited(app_client):
    c = app_client
    for _ in range(8):
        assert _login(c, "admin@test.local", "wrong password xx").status_code == 401
    r = _login(c, "admin@test.local", ADMIN_PW)  # even the right password is refused for now
    assert r.status_code == 429 and r.json()["error"]["code"] == "rate_limited"


def test_api_key_acts_as_service_admin(app_client, monkeypatch):
    monkeypatch.setenv("FINSIGHT_API_KEY", "service-test-key-123")
    c = app_client
    assert c.get("/api/v1/instruments", headers={"X-API-Key": "service-test-key-123"}).status_code == 200
    assert c.get("/api/v1/instruments", headers={"X-API-Key": "wrong"}).status_code == 401


def test_disabled_mode_is_local_admin(db_url, session_factory, monkeypatch):  # noqa: F811
    monkeypatch.setenv("FINSIGHT_AUTH", "disabled")
    with TestClient(create_app(create_engine(db_url))) as c:
        assert c.get("/api/v1/auth/me").json()["user"]["kind"] == "local"
        assert c.post("/api/v1/auth/login", json={"email": "a@b.c", "password": "x"}).status_code == 400


def test_api_docs_can_be_turned_off(db_url, monkeypatch):  # noqa: F811
    monkeypatch.setenv("FINSIGHT_API_DOCS", "false")
    with TestClient(create_app(create_engine(db_url))) as c:
        assert c.get("/docs").status_code == 404 and c.get("/openapi.json").status_code == 404


def test_ops_metrics_is_admin_only_and_uses_route_templates(app_client):
    from finsight.core import metrics
    metrics.reset()
    c = app_client
    assert c.get("/ops/metrics").status_code == 401
    _login(c, "viewer@test.local", VIEWER_PW)
    assert c.get("/ops/metrics").status_code == 403
    _login(c, "admin@test.local", ADMIN_PW)
    c.get("/api/v1/forecasts/does-not-exist")
    m = c.get("/ops/metrics").json()
    assert "GET /api/v1/forecasts/{run_id}" in m["routes"]
    assert not any("does-not-exist" in k for k in m["routes"])  # raw ids never become metric keys
    assert m["requests"] >= 4 and "forecast_jobs" in m and m["active_sessions"] >= 1


def test_cross_site_login_is_blocked(app_client):
    r = app_client.post("/api/v1/auth/login", json={"email": "admin@test.local", "password": ADMIN_PW},
                        headers={"Origin": "https://evil.example"})
    assert r.status_code == 403 and "finsight_session" not in r.headers.get("set-cookie", "")
