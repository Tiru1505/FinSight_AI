"""Password hashing and session tokens (standard library only).

- Passwords: scrypt (N=2^15, r=8, p=1, 32-byte key, 16-byte random salt), stored as
  `scrypt$N$r$p$salt$hash` (base64). Verification is constant-time.
- Sessions: 32 random bytes (URL-safe) given to the browser in an HttpOnly cookie; only the
  SHA-256 of the token is stored, so a database leak doesn't expose live sessions.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets

N, R, P, DKLEN = 2**15, 8, 1, 32
MIN_PASSWORD_LEN = 12


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def check_password_policy(password: str) -> None:
    if len(password) < MIN_PASSWORD_LEN:
        raise ValueError(f"password must be at least {MIN_PASSWORD_LEN} characters")
    if password.strip() != password:
        raise ValueError("password must not start or end with spaces")


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=N, r=R, p=P, dklen=DKLEN, maxmem=2**26)
    return f"scrypt${N}${R}${P}${_b64(salt)}${_b64(dk)}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt, expected = stored.split("$")
        if algo != "scrypt":
            return False
        dk = hashlib.scrypt(password.encode(), salt=_unb64(salt), n=int(n), r=int(r), p=int(p),
                            dklen=len(_unb64(expected)), maxmem=2**26)
        return hmac.compare_digest(dk, _unb64(expected))
    except (ValueError, TypeError):
        return False


def new_session_token() -> tuple[str, str]:
    """Return (token for the cookie, SHA-256 hex to store)."""
    token = secrets.token_urlsafe(32)
    return token, token_hash(token)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()
