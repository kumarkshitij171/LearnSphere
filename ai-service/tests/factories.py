"""Builders shared by the unit and integration suites."""

import base64
import hashlib
import hmac
import json
import time
from typing import Any

from ai_service.config import Settings

SECRET = "test-access-secret"
INTERNAL_KEY = "test-internal-key"


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def make_token(payload: dict[str, Any], secret: str = SECRET, header: dict[str, Any] | None = None) -> str:
    """A JWT signed like the backend's access token (HS256 unless `header` says otherwise)."""
    head = b64url(json.dumps(header or {"alg": "HS256", "typ": "JWT"}).encode())
    body = b64url(json.dumps(payload).encode())
    signature = hmac.new(secret.encode(), f"{head}.{body}".encode(), hashlib.sha256).digest()
    return f"{head}.{body}.{b64url(signature)}"


def access_token(
    user_id: str = "user-1", role: str = "STUDENT", *, ttl: int = 900, secret: str = SECRET, **extra: Any
) -> str:
    """The backend's access-token payload: {id, email, role, name, iat, exp}."""
    now = int(time.time())
    payload: dict[str, Any] = {
        "id": user_id,
        "email": f"{user_id}@example.com",
        "role": role,
        "name": "Test User",
        "iat": now,
        "exp": now + ttl,
        **extra,
    }
    return make_token(payload, secret)


def make_settings(**overrides: Any) -> Settings:
    """Settings that never read .env or the shell's secrets."""
    values: dict[str, Any] = {
        "database_url": "postgresql+asyncpg://unused:unused@localhost:1/unused",
        "access_token_secret": SECRET,
        "internal_api_key": INTERNAL_KEY,
        **overrides,
    }
    return Settings(_env_file=None, **values)
