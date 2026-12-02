import base64
import binascii
import hashlib
import hmac
import json
import math
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import TypeGuard

_SEGMENT = re.compile(r"^[A-Za-z0-9_-]*$")
_MAX_TOKEN_LENGTH = 8192


@dataclass(frozen=True, slots=True)
class Claims:
    user_id: str
    email: str | None
    name: str | None
    role: str | None


class AccessTokenVerifier:
    """Verifies the backend's HS256 access token, as order-service does. Verify-only: never mints one.

    The algorithm is pinned, so `none` and algorithm-confusion tokens are refused; `exp` is required.
    """

    CLOCK_SKEW_SECONDS = 5

    def __init__(self, secret: str, clock: Callable[[], float] = time.time) -> None:
        self._secret = secret.encode("utf-8")
        self._clock = clock

    def verify(self, token: str | None) -> Claims | None:
        if not token or len(token) > _MAX_TOKEN_LENGTH:
            return None
        parts = token.split(".")
        if len(parts) != 3:
            return None
        try:
            header = _decode_json(parts[0])
            if not isinstance(header, dict) or header.get("alg") != "HS256":
                return None
            signing_input = f"{parts[0]}.{parts[1]}".encode("ascii")
            expected = hmac.new(self._secret, signing_input, hashlib.sha256).digest()
            if not hmac.compare_digest(expected, _decode(parts[2])):
                return None
            payload = _decode_json(parts[1])
        except (ValueError, UnicodeError, binascii.Error, RecursionError):
            return None
        if not isinstance(payload, dict):
            return None

        now = self._clock()
        exp = payload.get("exp")
        if not _is_number(exp) or exp + self.CLOCK_SKEW_SECONDS < now:
            return None
        nbf = payload.get("nbf")
        if nbf is not None and (not _is_number(nbf) or nbf - self.CLOCK_SKEW_SECONDS > now):
            return None
        user_id = payload.get("id")
        if not isinstance(user_id, str) or not user_id.strip():
            return None
        return Claims(user_id, _text(payload, "email"), _text(payload, "name"), _text(payload, "role"))


def _decode(segment: str) -> bytes:
    if not _SEGMENT.fullmatch(segment):
        raise ValueError("not base64url")
    return base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4))


def _refuse_constant(name: str) -> object:
    raise ValueError(f"{name} is not JSON")


def _decode_json(segment: str) -> object:
    # Python reads Infinity and NaN, which JSON does not have; order-service's parser refuses them too.
    return json.loads(_decode(segment), parse_constant=_refuse_constant)


def _is_number(value: object) -> TypeGuard[int | float]:
    # 1e400 still parses, as inf, which is no usable time either
    return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)


def _text(payload: dict[str, object], field: str) -> str | None:
    value = payload.get(field)
    return value if isinstance(value, str) else None
