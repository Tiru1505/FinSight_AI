"""Request dependencies: DB session, authentication and authorisation.

FINSIGHT_AUTH controls the boundary:
- "required" (default; always in production): every /api/v1 route needs a signed-in user
  (session cookie) or the service API key. Roles: viewer = read + ask the assistant;
  admin = also run jobs and backtests and upload or delete documents.
- "disabled" (local development on 127.0.0.1 only): requests act as a local admin. If
  FINSIGHT_API_KEY is set, the X-API-Key header is still required.

Cookie sessions also pass an Origin check on state-changing requests (CSRF defence in
addition to SameSite=Strict). /health and /ready are always open.
"""

from __future__ import annotations

import hmac
import os
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import urlparse

from fastapi import Depends, Header, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from finsight.core.errors import ApiError
from finsight.core.security import token_hash

SESSION_COOKIE = "finsight_session"
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


@dataclass(frozen=True)
class Principal:
    id: int | None
    email: str
    role: str  # admin | viewer
    kind: str  # session | api_key | local
    name: str | None = None


def auth_mode() -> str:
    mode = os.environ.get("FINSIGHT_AUTH", "required").strip().lower()
    return mode if mode in ("required", "disabled") else "required"


def allowed_origins() -> set[str]:
    raw = os.environ.get("FINSIGHT_CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173")
    return {o.strip().rstrip("/") for o in raw.split(",") if o.strip()}


def get_session(request: Request) -> Iterator[Session]:
    with request.app.state.session_factory() as session:
        yield session


def _api_key_ok(x_api_key: str | None) -> bool | None:
    """None = no API key configured; otherwise whether the header matches."""
    expected = os.environ.get("FINSIGHT_API_KEY")
    if not expected:
        return None
    return bool(x_api_key) and hmac.compare_digest(x_api_key, expected)


def _check_origin(request: Request) -> None:
    if request.method in SAFE_METHODS:
        return
    origin = request.headers.get("origin") or request.headers.get("referer")
    if not origin:
        return  # non-browser clients (curl, tests) don't send Origin; SameSite still applies
    parsed = urlparse(origin)
    base = f"{parsed.scheme}://{parsed.netloc}".rstrip("/")
    same_host = parsed.netloc == request.headers.get("host")
    if base not in allowed_origins() and not same_host:
        raise ApiError(403, "forbidden", "Cross-site request blocked.")


def current_principal(request: Request, session: Session = Depends(get_session),
                      x_api_key: str | None = Header(default=None)) -> Principal:
    from finsight.db.models import User, UserSession

    key = _api_key_ok(x_api_key)
    if key is True:
        return Principal(None, "service", "admin", "api_key")
    if auth_mode() == "disabled":
        if key is False:
            raise ApiError(401, "unauthorized", "Missing or invalid X-API-Key header.")
        return Principal(None, "local", "admin", "local")

    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        raise ApiError(401, "unauthorized", "Sign in required.")
    row = session.execute(select(UserSession, User).join(User, User.id == UserSession.user_id)
                          .where(UserSession.token_hash == token_hash(token))).first()
    now = datetime.now(timezone.utc)
    if row is None or row[0].expires_at <= now or not row[1].is_active:
        raise ApiError(401, "unauthorized", "Your session has expired. Please sign in again.")
    _check_origin(request)
    return Principal(row[1].id, row[1].email, row[1].role, "session", row[1].display_name)


def require_viewer(principal: Principal = Depends(current_principal)) -> Principal:
    return principal


def require_admin(principal: Principal = Depends(current_principal)) -> Principal:
    if principal.role != "admin":
        raise ApiError(403, "forbidden", "This action needs an admin account.")
    return principal


# Backwards-compatible name used by older routers.
require_api_key = require_viewer
