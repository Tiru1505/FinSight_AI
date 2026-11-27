"""Sign in / sign out / who am I.

Sessions last FINSIGHT_SESSION_HOURS (default 12). The cookie is HttpOnly, SameSite=Strict,
Path=/, and Secure when FINSIGHT_COOKIE_SECURE=true (set it in production behind HTTPS).
Failed sign-ins are rate-limited per client address and per email (in memory, per process).
Error messages don't reveal whether an email exists.
"""

from __future__ import annotations

import os
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from finsight.api.deps import SESSION_COOKIE, Principal, _check_origin, auth_mode, current_principal, get_session
from finsight.core.errors import ApiError
from finsight.core.security import new_session_token, token_hash, verify_password

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])
SessionDep = Annotated[Session, Depends(get_session)]
MAX_FAILURES, WINDOW_S = 8, 15 * 60
_failures: dict[str, deque] = defaultdict(deque)
_lock = threading.Lock()


class LoginIn(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=256)


def _limited(*keys: str) -> bool:
    now = time.monotonic()
    with _lock:
        for k in keys:
            q = _failures[k]
            while q and now - q[0] > WINDOW_S:
                q.popleft()
            if len(q) >= MAX_FAILURES:
                return True
    return False


def _record_failure(*keys: str) -> None:
    with _lock:
        for k in keys:
            _failures[k].append(time.monotonic())


def reset_rate_limits() -> None:  # tests
    with _lock:
        _failures.clear()


@router.post("/login", summary="Sign in with email and password")
def login(body: LoginIn, request: Request, response: Response, session: SessionDep) -> dict:
    from finsight.db.models import User, UserSession

    if auth_mode() == "disabled":
        raise ApiError(400, "auth_disabled", "Sign-in is disabled on this server (FINSIGHT_AUTH=disabled).")
    _check_origin(request)  # no login CSRF (signing a victim into someone else's account)
    email = body.email.strip().lower()
    ip = request.client.host if request.client else "unknown"
    keys = (f"ip:{ip}", f"email:{email}")
    if _limited(*keys):
        raise ApiError(429, "rate_limited", "Too many failed sign-in attempts. Try again in 15 minutes.")
    user = session.scalar(select(User).where(User.email == email))
    if user is None or not user.is_active or not verify_password(body.password, user.password_hash):
        _record_failure(*keys)
        raise ApiError(401, "invalid_credentials", "Email or password is incorrect.")
    token, digest = new_session_token()
    hours = float(os.environ.get("FINSIGHT_SESSION_HOURS", "12"))
    now = datetime.now(timezone.utc)
    session.execute(delete(UserSession).where(UserSession.user_id == user.id, UserSession.expires_at < now))
    session.add(UserSession(token_hash=digest, user_id=user.id, expires_at=now + timedelta(hours=hours), ip=ip,
                            user_agent=(request.headers.get("user-agent") or "")[:256]))
    user.last_login_at = now
    session.commit()
    response.set_cookie(SESSION_COOKIE, token, max_age=int(hours * 3600), httponly=True, samesite="strict",
                        secure=os.environ.get("FINSIGHT_COOKIE_SECURE", "false").lower() == "true", path="/")
    return {"email": user.email, "role": user.role}


@router.post("/logout", summary="Sign out (ends this session)")
def logout(request: Request, response: Response, session: SessionDep) -> dict:
    from finsight.db.models import UserSession

    token = request.cookies.get(SESSION_COOKIE)
    if token:
        session.execute(delete(UserSession).where(UserSession.token_hash == token_hash(token)))
        session.commit()
    response.delete_cookie(SESSION_COOKIE, path="/")
    return {"signed_out": True}


@router.get("/me", summary="Current user and auth mode")
def me(request: Request, session: SessionDep) -> dict:
    try:
        p: Principal = current_principal(request, session, request.headers.get("x-api-key"))
    except ApiError:
        return {"auth": auth_mode(), "user": None}
    return {"auth": auth_mode(), "user": {"email": p.email, "role": p.role, "kind": p.kind}}
