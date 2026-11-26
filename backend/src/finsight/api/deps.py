"""Request dependencies: DB session and the local-development auth boundary."""

from __future__ import annotations

import hmac
import os
from collections.abc import Iterator

from fastapi import Header, Request
from sqlalchemy.orm import Session

from finsight.core.errors import ApiError


def get_session(request: Request) -> Iterator[Session]:
    with request.app.state.session_factory() as session:
        yield session


def require_api_key(x_api_key: str | None = Header(default=None)) -> None:
    """If FINSIGHT_API_KEY is set, every /api/v1 call needs a matching X-API-Key header.

    Unset (the local default) means open access on localhost. This is a placeholder
    boundary, not user authentication; real auth arrives in Phase 10.
    """
    expected = os.environ.get("FINSIGHT_API_KEY")
    if not expected:
        return
    if not x_api_key or not hmac.compare_digest(x_api_key, expected):
        raise ApiError(401, "unauthorized", "Missing or invalid X-API-Key header.")
