"""Google sign-in, account approval, admin user management and personal stock lists.

Google itself is never called: the token exchange and signature check are replaced.
"""

import warnings
from urllib.parse import parse_qs, urlparse

import pytest
from sqlalchemy import create_engine, select, update

with warnings.catch_warnings():
    warnings.simplefilter("ignore", DeprecationWarning)
    from fastapi.testclient import TestClient

from finsight.api.app import create_app
from finsight.core import google_oidc
from finsight.core.security import hash_password
from finsight.db.models import User
from test_db import db_url, session_factory  # noqa: F401
from test_jobs import seed_bars

PW = "a long test only password"


@pytest.fixture
def c(db_url, session_factory, monkeypatch):  # noqa: F811
    monkeypatch.setenv("FINSIGHT_AUTH", "required")
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "client-id")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "client-secret")
    seed_bars(session_factory, "AAPL", n=400)
    with session_factory.begin() as s:
        s.add(User(email="admin@test.local", password_hash=hash_password(PW), role="admin", is_active=True))
    with TestClient(create_app(create_engine(db_url)), follow_redirects=False) as client:
        yield client


def google(c, monkeypatch, email="ana@gmail.com", sub="g-1", **over):
    """Run the whole browser round trip with a stand-in for Google."""
    r = c.get("/api/v1/auth/google/start")
    assert r.status_code == 303
    q = parse_qs(urlparse(r.headers["location"]).query)
    claims = {"sub": sub, "email": email, "email_verified": True, "name": "Ana", "nonce": q["nonce"][0]} | over
    seen = {}
    monkeypatch.setattr(google_oidc, "_exchange", lambda code, verifier: seen.update(code=code, v=verifier) or "tok")
    monkeypatch.setattr(google_oidc, "_verify", lambda token: claims)
    back = c.get("/api/v1/auth/google/callback", params={"code": "abc", "state": q["state"][0]})
    assert back.status_code == 303
    return back, q, seen


def admin(c):
    c.cookies.clear()
    assert c.post("/api/v1/auth/login", json={"email": "admin@test.local", "password": PW}).status_code == 200


def user_id(c, email):
    return next(u["id"] for u in c.get("/api/v1/admin/users").json()["items"] if u["email"] == email)


# ---- Google ---------------------------------------------------------------------------------

def test_hidden_when_not_configured(c, monkeypatch):
    assert c.get("/api/v1/auth/me").json()["google_url"].endswith("/api/v1/auth/google/start")
    monkeypatch.delenv("GOOGLE_CLIENT_SECRET")
    assert c.get("/api/v1/auth/me").json()["google_url"] is None
    for url in ("start", "callback"):  # a friendly page, not raw JSON
        r = c.get(f"/api/v1/auth/google/{url}")
        assert r.status_code == 303 and r.headers["location"] == "http://localhost:5173/?signin=not_setup"


def test_start_uses_pkce_state_nonce_and_never_leaks_the_secret(c):
    r = c.get("/api/v1/auth/google/start")
    q = parse_qs(urlparse(r.headers["location"]).query)
    assert r.headers["location"].startswith("https://accounts.google.com/")
    assert q["redirect_uri"] == ["http://localhost:5173/api/v1/auth/google/callback"]
    assert q["code_challenge_method"] == ["S256"] and q["state"] and q["nonce"]
    assert "client-secret" not in r.headers["location"]
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie


def test_new_account_waits_for_approval_then_gets_in(c, monkeypatch):
    back, _, _ = google(c, monkeypatch)
    assert back.headers["location"] == "http://localhost:5173/?signin=waiting"
    assert "finsight_session" not in c.cookies and c.get("/api/v1/instruments").status_code == 401
    admin(c)
    people = c.get("/api/v1/admin/users").json()["items"]
    assert people[0]["email"] == "ana@gmail.com" and people[0]["status"] == "waiting"
    assert c.patch(f"/api/v1/admin/users/{people[0]['id']}", json={"status": "active"}).json()["status"] == "active"
    c.cookies.clear()
    back, _, seen = google(c, monkeypatch)
    assert back.headers["location"] == "http://localhost:5173/" and seen["code"] == "abc" and seen["v"]
    me = c.get("/api/v1/auth/me").json()["user"]
    assert me["email"] == "ana@gmail.com" and me["name"] == "Ana" and me["role"] == "viewer"
    assert c.get("/api/v1/admin/users").status_code == 403


def test_signup_modes(c, monkeypatch):
    monkeypatch.setenv("FINSIGHT_GOOGLE_SIGNUP", "closed")
    assert google(c, monkeypatch)[0].headers["location"].endswith("?signin=closed")
    monkeypatch.setenv("FINSIGHT_GOOGLE_SIGNUP", "open")
    assert google(c, monkeypatch)[0].headers["location"] == "http://localhost:5173/"


def test_listed_admin_email_becomes_admin_only_if_google_runs_the_mailbox(c, monkeypatch):
    monkeypatch.setenv("FINSIGHT_ADMIN_EMAILS", "Boss@Gmail.com, boss@corp.example")
    assert google(c, monkeypatch, "boss@gmail.com", "g-9")[0].headers["location"].endswith("/admin")
    assert c.get("/api/v1/admin/users").status_code == 200
    c.cookies.clear()
    # A Google account using someone else's non-Google address isn't proof enough.
    assert google(c, monkeypatch, "boss@corp.example", "g-8")[0].headers["location"].endswith("?signin=waiting")


@pytest.mark.parametrize("over, reason", [
    ({"email_verified": False}, "email_unverified"), ({"nonce": "replayed"}, "google_failed"), ({"sub": ""}, "email_unverified")])
def test_bad_identity_is_refused(c, monkeypatch, over, reason):
    assert google(c, monkeypatch, **over)[0].headers["location"].endswith(f"?signin={reason}")
    assert "finsight_session" not in c.cookies


def test_wrong_state_missing_cookie_cancel_and_bad_signature(c, monkeypatch):
    c.get("/api/v1/auth/google/start")
    r = c.get("/api/v1/auth/google/callback", params={"code": "x", "state": "forged"})
    assert r.headers["location"].endswith("?signin=expired")
    r = c.get("/api/v1/auth/google/callback", params={"code": "x", "state": "y"})  # no flow cookie any more
    assert r.headers["location"].endswith("?signin=expired")
    assert c.get("/api/v1/auth/google/callback?error=access_denied").headers["location"].endswith("?signin=cancelled")

    q = parse_qs(urlparse(c.get("/api/v1/auth/google/start").headers["location"]).query)
    monkeypatch.setattr(google_oidc, "_exchange", lambda *a: "tok")

    def bad(token):
        raise ValueError("wrong audience")
    monkeypatch.setattr(google_oidc, "_verify", bad)
    r = c.get("/api/v1/auth/google/callback", params={"code": "x", "state": q["state"][0]})
    assert r.headers["location"].endswith("?signin=google_failed")


def test_links_existing_account_by_email_only_when_safe(c, monkeypatch, session_factory):  # noqa: F811
    with session_factory.begin() as s:
        s.add_all([User(email="p@gmail.com", password_hash=hash_password(PW), role="viewer", is_active=True),
                   User(email="p@corp.example", password_hash=hash_password(PW), role="viewer", is_active=True)])
    assert google(c, monkeypatch, "p@gmail.com", "g-2")[0].headers["location"] == "http://localhost:5173/"
    c.cookies.clear()
    assert google(c, monkeypatch, "p@corp.example", "g-3")[0].headers["location"].endswith("?signin=not_linked")
    assert google(c, monkeypatch, "p@gmail.com", "g-other")[0].headers["location"].endswith("?signin=not_linked")
    # Google-run company domain (hd claim) is fine.
    assert google(c, monkeypatch, "p@corp.example", "g-3", hd="corp.example")[0].headers["location"].endswith(":5173/")


def test_disabled_account_stays_out_even_if_listed_as_admin(c, monkeypatch, session_factory):  # noqa: F811
    monkeypatch.setenv("FINSIGHT_ADMIN_EMAILS", "ana@gmail.com")
    google(c, monkeypatch)
    with session_factory.begin() as s:
        s.execute(update(User).where(User.email == "ana@gmail.com").values(is_active=False))
    c.cookies.clear()
    assert google(c, monkeypatch)[0].headers["location"].endswith("?signin=disabled")
    with session_factory() as s:
        assert s.scalar(select(User.is_active).where(User.email == "ana@gmail.com")) is False


def test_google_only_account_cannot_use_a_password(c, monkeypatch):
    monkeypatch.setenv("FINSIGHT_GOOGLE_SIGNUP", "open")
    google(c, monkeypatch)
    c.cookies.clear()
    assert c.post("/api/v1/auth/login", json={"email": "ana@gmail.com", "password": "x"}).status_code == 401


# ---- admin ----------------------------------------------------------------------------------

def test_admin_can_disable_and_change_role_but_not_lock_everyone_out(c, monkeypatch):
    monkeypatch.setenv("FINSIGHT_GOOGLE_SIGNUP", "open")
    google(c, monkeypatch)
    ana_session = c.cookies.get("finsight_session")
    admin(c)
    me, ana = user_id(c, "admin@test.local"), user_id(c, "ana@gmail.com")
    assert c.patch(f"/api/v1/admin/users/{me}", json={"role": "viewer"}).json()["error"]["code"] == "own_account"
    assert c.patch(f"/api/v1/admin/users/{me}", json={"status": "disabled"}).status_code == 409
    assert c.patch(f"/api/v1/admin/users/{ana}", json={"role": "admin"}).json()["role"] == "admin"
    assert c.patch(f"/api/v1/admin/users/{ana}", json={"role": "viewer"}).json()["role"] == "viewer"
    assert c.patch(f"/api/v1/admin/users/{ana}", json={"role": "owner"}).status_code == 422
    assert c.patch("/api/v1/admin/users/999999", json={"role": "viewer"}).status_code == 404
    assert c.patch(f"/api/v1/admin/users/{ana}", json={"status": "disabled"}).json()["status"] == "disabled"
    c.cookies.clear()
    c.cookies.set("finsight_session", ana_session)
    assert c.get("/api/v1/instruments").status_code == 401


def test_admin_routes_reject_viewers_and_other_sites(c, monkeypatch):
    monkeypatch.setenv("FINSIGHT_GOOGLE_SIGNUP", "open")
    google(c, monkeypatch)
    for method, url in [("get", "users"), ("get", "overview"), ("patch", "users/1")]:
        assert c.request(method, f"/api/v1/admin/{url}", json={}).status_code == 403
    admin(c)
    r = c.patch("/api/v1/admin/users/1", json={"role": "viewer"}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403 and r.json()["error"]["message"] == "Cross-site request blocked."
    assert c.get("/api/v1/admin/overview").json()["users"] == 2


# ---- stock list and summaries ---------------------------------------------------------------

def test_stock_list_is_personal_and_keeps_order(c, monkeypatch):
    monkeypatch.setenv("FINSIGHT_GOOGLE_SIGNUP", "open")
    google(c, monkeypatch)
    assert c.get("/api/v1/watchlist").json() == {"symbols": [], "saved_to_account": True}
    r = c.put("/api/v1/watchlist", json={"symbols": ["MSFT", "AAPL", "MSFT"]})
    assert r.json()["symbols"] == ["MSFT", "AAPL"]
    assert c.get("/api/v1/watchlist").json()["symbols"] == ["MSFT", "AAPL"]
    r = c.put("/api/v1/watchlist", json={"symbols": ["AAPL", "DOGE"]})
    assert r.status_code == 400 and c.get("/api/v1/watchlist").json()["symbols"] == ["MSFT", "AAPL"]
    admin(c)
    assert c.get("/api/v1/watchlist").json()["symbols"] == []  # someone else's list is separate
    assert c.put("/api/v1/watchlist", json={"symbols": []}).status_code == 200


def test_local_mode_has_no_account_list(c, monkeypatch):
    monkeypatch.setenv("FINSIGHT_AUTH", "disabled")
    assert c.get("/api/v1/watchlist").json()["saved_to_account"] is False
    assert c.put("/api/v1/watchlist", json={"symbols": ["AAPL"]}).json()["error"]["code"] == "no_account"


def test_overview_has_plain_facts(c):
    admin(c)
    items = {i["symbol"]: i for i in c.get("/api/v1/overview").json()["items"]}
    a = items["AAPL"]
    assert a["name"] == "Apple" and a["price"] > 0 and len(a["spark"]) == 30
    y = a["year"]
    assert y["day_low_pct"] < y["day_high_pct"] and y["worst_fall_pct"] <= 0 and y["low"] <= a["price"] <= y["high"]
    assert y["mood"] in ("calm", "moderate", "jumpy")
    assert items["TCS.NS"]["price"] is None and items["TCS.NS"]["year"] is None  # no data: no made-up numbers
