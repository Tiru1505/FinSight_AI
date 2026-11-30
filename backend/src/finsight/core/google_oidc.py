"""Google sign-in: OpenID Connect authorization-code flow with state, nonce and PKCE.

Docs: https://developers.google.com/identity/openid-connect/openid-connect
The flow runs on the server, so no Google script loads in the page (the CSP stays 'self').
Only the `openid email profile` scopes are requested and no Google tokens are stored.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
from dataclasses import dataclass
from urllib.parse import urlencode

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
CALLBACK_PATH = "/api/v1/auth/google/callback"
START_PATH = "/api/v1/auth/google/start"


class GoogleSignInError(Exception):
    """`code` is a short, safe reason shown to the user."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class GoogleIdentity:
    sub: str
    email: str
    name: str | None
    authoritative: bool  # Google runs this mailbox, so a match by email address is safe


def public_url() -> str:
    return os.environ.get("FINSIGHT_PUBLIC_URL", "").strip().rstrip("/") or "http://localhost:5173"


def redirect_uri() -> str:
    return public_url() + CALLBACK_PATH


def _credentials() -> tuple[str, str]:
    return os.environ.get("GOOGLE_CLIENT_ID", "").strip(), os.environ.get("GOOGLE_CLIENT_SECRET", "").strip()


def enabled() -> bool:
    return all(_credentials())


def signup_mode() -> str:
    """approval (default): an admin approves new accounts. open: active at once. closed: existing accounts only."""
    mode = os.environ.get("FINSIGHT_GOOGLE_SIGNUP", "approval").strip().lower()
    return mode if mode in ("approval", "open", "closed") else "approval"


def admin_emails() -> set[str]:
    return {e.strip().lower() for e in os.environ.get("FINSIGHT_ADMIN_EMAILS", "").split(",") if e.strip()}


def begin() -> tuple[str, str]:
    """(URL to send the browser to, value for the short-lived HttpOnly flow cookie)."""
    state, nonce, verifier = (secrets.token_urlsafe(32) for _ in range(3))
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    url = AUTH_URL + "?" + urlencode({
        "client_id": _credentials()[0], "redirect_uri": redirect_uri(), "response_type": "code",
        "scope": "openid email profile", "state": state, "nonce": nonce, "prompt": "select_account",
        "code_challenge": challenge, "code_challenge_method": "S256"})
    return url, f"{state}.{nonce}.{verifier}"


def _exchange(code: str, verifier: str) -> str:
    import requests

    cid, secret = _credentials()
    r = requests.post(TOKEN_URL, timeout=10, data={
        "code": code, "client_id": cid, "client_secret": secret, "redirect_uri": redirect_uri(),
        "grant_type": "authorization_code", "code_verifier": verifier})
    if r.status_code != 200:
        raise GoogleSignInError("google_failed")
    return r.json()["id_token"]


def _verify(token: str) -> dict:
    from google.auth.transport.requests import Request
    from google.oauth2 import id_token

    return dict(id_token.verify_oauth2_token(token, Request(), _credentials()[0], clock_skew_in_seconds=10))


def finish(code: str | None, state: str | None, flow_cookie: str | None) -> GoogleIdentity:
    parts = (flow_cookie or "").split(".")
    if not code or not state or len(parts) != 3 or not hmac.compare_digest(state.encode(), parts[0].encode()):
        raise GoogleSignInError("expired")
    try:
        claims = _verify(_exchange(code, parts[2]))
    except GoogleSignInError:
        raise
    except Exception as exc:  # network failure, bad signature, wrong audience or issuer
        raise GoogleSignInError("google_failed") from exc
    if not hmac.compare_digest(str(claims.get("nonce", "")).encode(), parts[1].encode()):
        raise GoogleSignInError("google_failed")
    email = str(claims.get("email", "")).strip().lower()
    if not claims.get("sub") or not email or len(email) > 254 or claims.get("email_verified") is not True:
        raise GoogleSignInError("email_unverified")
    return GoogleIdentity(sub=str(claims["sub"]), email=email, name=(str(claims.get("name") or "")[:128] or None),
                          authoritative=email.endswith("@gmail.com") or bool(claims.get("hd")))
