"""Admin dashboard API: people and system health. Every route needs an admin."""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from sqlalchemy import delete, func, select, text
from sqlalchemy.orm import Session

from finsight.api.deps import Principal, get_session, require_admin
from finsight.core import google_oidc, metrics
from finsight.core.errors import ApiError
from finsight.db.models import User, UserSession

router = APIRouter(prefix="/api/v1/admin", tags=["admin"], dependencies=[Depends(require_admin)])
SessionDep = Annotated[Session, Depends(get_session)]


def system_overview(request: Request) -> dict:
    out = metrics.snapshot()
    with request.app.state.engine.connect() as conn:
        def one(sql: str) -> int:
            return int(conn.execute(text(sql)).scalar() or 0)

        jobs = conn.execute(text("SELECT status, count(*) FROM forecast_jobs GROUP BY status")).all()
        out["forecast_jobs"] = {k: int(v) for k, v in jobs}
        out["documents"] = one("SELECT count(*) FROM documents")
        out["assistant_queries_24h"] = one(
            "SELECT count(*) FROM assistant_queries WHERE created_at > now() - interval '24 hours'")
        out["active_sessions"] = one("SELECT count(*) FROM user_sessions WHERE expires_at > now()")
        out["users"] = one("SELECT count(*) FROM users")
        out["users_waiting"] = one("SELECT count(*) FROM users WHERE NOT approved")
    return out


@router.get("/overview", summary="Requests, jobs, documents and people at a glance")
def overview(request: Request) -> dict:
    return system_overview(request)


def _out(u: User) -> dict:
    return {"id": u.id, "email": u.email, "name": u.display_name, "role": u.role,
            "status": "waiting" if not u.approved else "active" if u.is_active else "disabled",
            "sign_in": [m for m, on in (("google", u.google_sub), ("password", u.password_hash)) if on],
            "fixed_admin": u.email in google_oidc.admin_emails(),
            "created_at": u.created_at.isoformat(),
            "last_login_at": u.last_login_at.isoformat() if u.last_login_at else None}


@router.get("/users", summary="All accounts, people waiting first")
def list_users(session: SessionDep) -> dict:
    return {"items": [_out(u) for u in session.scalars(select(User).order_by(User.approved, User.created_at))],
            "signup": google_oidc.signup_mode(), "google_enabled": google_oidc.enabled()}


class UserPatch(BaseModel):
    status: Literal["active", "disabled"] | None = None
    role: Literal["admin", "viewer"] | None = None


def _lock(session: Session, user_id: int) -> User:
    # Lock the admin rows too, so two concurrent changes can't remove the last admin.
    session.scalars(select(User.id).where(User.role == "admin").order_by(User.id).with_for_update()).all()
    user = session.get(User, user_id, with_for_update=True)
    if user is None:
        raise ApiError(404, "not_found", "That account does not exist.")
    return user


def _guard(session: Session, user: User, me: Principal) -> None:
    """Refuse changes that could lock everyone out."""
    if user.id == me.id:
        raise ApiError(409, "own_account", "You can't remove your own access. Ask another admin.")
    if user.role == "admin" and user.is_active:
        others = session.scalar(select(func.count()).select_from(User).where(
            User.role == "admin", User.is_active, User.id != user.id))
        if not others:
            raise ApiError(409, "last_admin", "This is the last admin, so it can't be changed.")


@router.patch("/users/{user_id}", summary="Approve, disable, re-enable or change the role of an account")
def update_user(user_id: int, body: UserPatch, session: SessionDep,
                me: Annotated[Principal, Depends(require_admin)]) -> dict:
    user = _lock(session, user_id)
    if body.status == "disabled" or (body.role == "viewer" and user.role == "admin"):
        _guard(session, user, me)
    if body.status == "active":
        user.is_active = user.approved = True
    elif body.status == "disabled":
        user.is_active, user.approved = False, True
        session.execute(delete(UserSession).where(UserSession.user_id == user.id))
    if body.role:
        user.role = body.role
    session.commit()
    return _out(user)
