"""Sign in / sign out / who am I.

Sessions last FINSIGHT_SESSION_HOURS (default 12). The cookie is HttpOnly, SameSite=Strict,
Path=/, and Secure when FINSIGHT_COOKIE_SECURE=true (set it in production behind HTTPS).
Failed sign-ins are rate-limited per client address and per email (in memory, per process).
Error messages don't reveal whether an email exists.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from finsight.api.deps import SESSION_COOKIE, Principal, _check_origin, auth_mode, current_principal, get_session
from finsight.core import google_oidc
from finsight.core.errors import ApiError
from finsight.core.security import new_session_token, token_hash, verify_password

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])
SessionDep = Annotated[Session, Depends(get_session)]
log = logging.getLogger("finsight.auth")
FLOW_COOKIE, FLOW_PATH = "finsight_oauth", "/api/v1/auth/google"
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
    from finsight.db.models import User

    if auth_mode() == "disabled":
        raise ApiError(400, "auth_disabled", "Sign-in is disabled on this server (FINSIGHT_AUTH=disabled).")
    _check_origin(request)  # no login CSRF (signing a victim into someone else's account)
    email = body.email.strip().lower()
    ip = request.client.host if request.client else "unknown"
    keys = (f"ip:{ip}", f"email:{email}")
    if _limited(*keys):
        raise ApiError(429, "rate_limited", "Too many failed sign-in attempts. Try again in 15 minutes.")
    user = session.scalar(select(User).where(User.email == email))
    if (user is None or not user.is_active or not user.password_hash
            or not verify_password(body.password, user.password_hash)):
        _record_failure(*keys)
        raise ApiError(401, "invalid_credentials", "Email or password is incorrect.")
    _start_session(session, request, response, user)
    session.commit()
    return {"email": user.email, "role": user.role}


def _cookie_secure() -> bool:
    return os.environ.get("FINSIGHT_COOKIE_SECURE", "false").lower() == "true"


def _start_session(session: Session, request: Request, response: Response, user) -> None:
    from finsight.db.models import UserSession

    token, digest = new_session_token()
    hours = float(os.environ.get("FINSIGHT_SESSION_HOURS", "12"))
    now = datetime.now(timezone.utc)
    session.execute(delete(UserSession).where(UserSession.user_id == user.id, UserSession.expires_at < now))
    session.add(UserSession(token_hash=digest, user_id=user.id, expires_at=now + timedelta(hours=hours),
                            ip=request.client.host if request.client else "unknown",
                            user_agent=(request.headers.get("user-agent") or "")[:256]))
    user.last_login_at = now
    response.set_cookie(SESSION_COOKIE, token, max_age=int(hours * 3600), httponly=True, samesite="strict",
                        secure=_cookie_secure(), path="/")


def _google_user(session: Session, who: google_oidc.GoogleIdentity):
    """Find, link or create the account for a verified Google identity."""
    from finsight.db.models import User

    fixed_admin = who.authoritative and who.email in google_oidc.admin_emails()
    user = session.scalar(select(User).where(User.google_sub == who.sub))
    if user is None:
        user = session.scalar(select(User).where(User.email == who.email))
        if user is not None:
            # Same address, first Google sign-in: link only if Google runs that mailbox and
            # the account isn't already tied to a different Google account.
            if user.google_sub is not None or not who.authoritative:
                raise google_oidc.GoogleSignInError("not_linked")
            user.google_sub = who.sub
    if user is None:
        mode = google_oidc.signup_mode()
        if mode == "closed" and not fixed_admin:
            raise google_oidc.GoogleSignInError("closed")
        ok = fixed_admin or mode == "open"
        user = User(email=who.email, google_sub=who.sub, role="viewer", is_active=ok, approved=ok)
        session.add(user)
    user.display_name = who.name or user.display_name
    if fixed_admin and (user.is_active or not user.approved):
        # Approve a waiting account, but never re-enable one an admin disabled.
        user.role = "admin"
        user.approved = user.is_active = True
    session.flush()
    return user


@router.get("/google/start", summary="Go to Google to sign in", include_in_schema=False)
def google_start() -> RedirectResponse:
    if auth_mode() == "disabled" or not google_oidc.enabled():
        # People reach this by clicking or typing a link, so show a page rather than raw JSON.
        return RedirectResponse(google_oidc.public_url() + "/?signin=not_setup", status_code=303)
    url, flow = google_oidc.begin()
    out = RedirectResponse(url, status_code=303, headers={"Cache-Control": "no-store"})
    # Lax: the browser must send it when Google redirects back. Holds only this attempt's secrets.
    out.set_cookie(FLOW_COOKIE, flow, max_age=600, httponly=True, samesite="lax", secure=_cookie_secure(),
                   path=FLOW_PATH)
    return out


@router.get("/google/callback", summary="Return from Google", include_in_schema=False)
def google_callback(request: Request, session: SessionDep, code: str | None = None, state: str | None = None,
                    error: str | None = None) -> RedirectResponse:
    def back(path: str) -> RedirectResponse:
        out = RedirectResponse(google_oidc.public_url() + path, status_code=303,
                               headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
        out.delete_cookie(FLOW_COOKIE, path=FLOW_PATH)
        return out

    if auth_mode() == "disabled" or not google_oidc.enabled():
        return back("/?signin=not_setup")
    try:
        if error:
            raise google_oidc.GoogleSignInError("cancelled")
        user = _google_user(session, google_oidc.finish(code, state, request.cookies.get(FLOW_COOKIE)))
        if not user.approved:
            session.commit()  # keep the request so an admin can see it
            return back("/?signin=waiting")
        if not user.is_active:
            session.rollback()
            return back("/?signin=disabled")
        out = back("/admin" if user.role == "admin" else "/")
        _start_session(session, request, out, user)
        session.commit()
        return out
    except google_oidc.GoogleSignInError as exc:
        session.rollback()
        log.warning("google sign-in refused: %s", exc.code)  # reason only, no personal data
        return back(f"/?signin={exc.code}")
    except IntegrityError:  # two first sign-ins at the same moment
        session.rollback()
        return back("/?signin=expired")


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
    # Absolute, so the flow cookie and Google's redirect always use the same host name.
    google_url = google_oidc.public_url() + google_oidc.START_PATH if google_oidc.enabled() else None
    try:
        p: Principal = current_principal(request, session, request.headers.get("x-api-key"))
    except ApiError:
        return {"auth": auth_mode(), "google_url": google_url, "user": None}
    return {"auth": auth_mode(), "google_url": google_url,
            "user": {"email": p.email, "name": p.name, "role": p.role, "kind": p.kind}}
