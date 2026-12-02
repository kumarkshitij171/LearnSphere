"""AccessTokenVerifier against the vectors of order-service's AccessTokenVerifierTest, and more."""

import hashlib
import hmac
import json
import math
from datetime import UTC, datetime
from typing import Any

import pytest

from ai_service.auth.jwt import AccessTokenVerifier, Claims
from tests.factories import SECRET, b64url, make_token

NOW = int(datetime(2026, 10, 8, 10, tzinfo=UTC).timestamp())
SKEW = AccessTokenVerifier.CLOCK_SKEW_SECONDS
HS256 = json.dumps({"alg": "HS256", "typ": "JWT"})
NON_FINITE = [math.inf, -math.inf, math.nan]
NON_FINITE_IDS = ["Infinity", "-Infinity", "NaN"]


def claims(**overrides: Any) -> dict[str, Any]:
    """The payload the backend's generateAccessToken signs: {id, email, role, name}, plus iat and exp."""
    return {
        "id": "clx123",
        "email": "student@example.com",
        "role": "STUDENT",
        "name": "Sam Student",
        "iat": NOW - 60,
        "exp": NOW + 300,
        **overrides,
    }


def without(field: str) -> dict[str, Any]:
    payload = claims()
    del payload[field]
    return payload


def signed_text(header: str, payload: str) -> str:
    """A token over raw JSON text, HS256-signed with the right secret whatever its header says."""
    signing_input = f"{b64url(header.encode())}.{b64url(payload.encode())}"
    signature = hmac.new(SECRET.encode(), signing_input.encode(), hashlib.sha256).digest()
    return f"{signing_input}.{b64url(signature)}"


def signed(header: object, payload: object) -> str:
    return signed_text(json.dumps(header), json.dumps(payload))


def claims_with(field: str, literal: str) -> str:
    """The claims as JSON text, `field` written as a literal json.dumps never writes, such as 1e400."""
    payload = claims()
    payload.pop(field, None)
    return f'{json.dumps(payload)[:-1]}, "{field}": {literal}}}'


def token_with_url_safe_signature() -> str:
    """A valid token whose signature holds '-' or '_', the characters base64url changes."""
    for n in range(100):
        token = make_token(claims(jti=n))
        if {"-", "_"} & set(token.rsplit(".", 1)[1]):
            return token
    pytest.fail("no signature used '-' or '_'")


@pytest.fixture
def verifier() -> AccessTokenVerifier:
    return AccessTokenVerifier(SECRET, clock=lambda: float(NOW))


def test_accepts_a_valid_backend_token(verifier: AccessTokenVerifier) -> None:
    assert verifier.verify(make_token(claims())) == Claims(
        user_id="clx123", email="student@example.com", name="Sam Student", role="STUDENT"
    )


def test_refuses_a_token_signed_with_another_secret(verifier: AccessTokenVerifier) -> None:
    assert verifier.verify(make_token(claims(), secret="other")) is None


def test_refuses_a_tampered_payload(verifier: AccessTokenVerifier) -> None:
    head, _, signature = make_token(claims()).split(".")
    forged = b64url(json.dumps(claims(role="ADMIN")).encode())
    assert verifier.verify(f"{head}.{forged}.{signature}") is None


def test_refuses_an_unsigned_alg_none_token(verifier: AccessTokenVerifier) -> None:
    head = b64url(json.dumps({"alg": "none"}).encode())
    body = b64url(json.dumps(claims()).encode())
    assert verifier.verify(f"{head}.{body}.") is None


@pytest.mark.parametrize(
    "header", [{"alg": "none"}, {"alg": "HS512"}, {"alg": "RS256"}, {"alg": "hs256"}, {"typ": "JWT"}]
)
def test_refuses_any_algorithm_but_hs256_even_with_a_valid_signature(
    verifier: AccessTokenVerifier, header: dict[str, Any]
) -> None:
    assert verifier.verify(make_token(claims(), header=header)) is None


@pytest.mark.parametrize(
    ("header", "payload"),
    [
        ("HS256", claims()),
        ([{"alg": "HS256"}], claims()),
        ({"alg": "HS256"}, [claims()]),
        ({"alg": "HS256"}, "clx123"),
        ({"alg": "HS256"}, None),
    ],
)
def test_refuses_a_header_or_payload_that_is_not_a_json_object(
    verifier: AccessTokenVerifier, header: object, payload: object
) -> None:
    assert verifier.verify(signed(header, payload)) is None


@pytest.mark.parametrize("exp", [NOW + 300, NOW, NOW - SKEW, NOW + 0.5])
def test_accepts_a_token_until_five_seconds_past_its_exp(verifier: AccessTokenVerifier, exp: float) -> None:
    assert verifier.verify(make_token(claims(exp=exp))) is not None


@pytest.mark.parametrize("exp", [NOW - SKEW - 1, NOW - 3600])
def test_refuses_an_expired_token(verifier: AccessTokenVerifier, exp: int) -> None:
    assert verifier.verify(make_token(claims(exp=exp))) is None


def test_measures_expiry_against_the_injected_clock() -> None:
    token = make_token(claims(exp=NOW))
    assert AccessTokenVerifier(SECRET, clock=lambda: NOW + 5.0).verify(token) is not None
    assert AccessTokenVerifier(SECRET, clock=lambda: NOW + 5.5).verify(token) is None


def test_refuses_a_token_without_exp(verifier: AccessTokenVerifier) -> None:
    assert verifier.verify(make_token(without("exp"))) is None


@pytest.mark.parametrize("exp", [str(NOW + 300), True, None, [NOW + 300], math.inf, math.nan], ids=repr)
def test_refuses_an_exp_that_is_not_a_finite_number(exp: object) -> None:
    # At epoch 0 even `true` (1) would lie in the future, so only the type check can refuse it.
    verifier = AccessTokenVerifier(SECRET, clock=lambda: 0.0)
    assert verifier.verify(make_token(claims(exp=exp))) is None


@pytest.mark.parametrize("nbf", [NOW - 60, NOW, NOW + SKEW])
def test_accepts_a_token_whose_nbf_has_passed_within_the_skew(
    verifier: AccessTokenVerifier, nbf: int
) -> None:
    assert verifier.verify(make_token(claims(nbf=nbf))) is not None


def test_refuses_a_token_that_is_not_valid_yet(verifier: AccessTokenVerifier) -> None:
    assert verifier.verify(make_token(claims(nbf=NOW + SKEW + 1))) is None


@pytest.mark.parametrize(
    "nbf", [math.inf, -math.inf, math.nan, str(NOW), True, False, [NOW], {"at": NOW}], ids=repr
)
def test_refuses_an_nbf_that_is_not_a_finite_number(verifier: AccessTokenVerifier, nbf: object) -> None:
    assert verifier.verify(make_token(claims(nbf=nbf))) is None


def test_reads_a_null_nbf_as_absent(verifier: AccessTokenVerifier) -> None:
    assert verifier.verify(make_token(claims(nbf=None))) is not None


@pytest.mark.parametrize(
    ("field", "literal", "accepted"),
    [
        ("exp", str(NOW + 300), True),
        ("exp", "1e400", False),
        ("nbf", str(NOW), True),
        ("nbf", "null", True),
        ("nbf", "1e400", False),
        ("nbf", "-1e400", False),
    ],
)
def test_reads_a_time_too_large_for_a_float_as_no_time(
    verifier: AccessTokenVerifier, field: str, literal: str, accepted: bool
) -> None:
    # 1e400 is valid JSON that parses as inf; only the finiteness check refuses it.
    assert (verifier.verify(signed_text(HS256, claims_with(field, literal))) is not None) is accepted


@pytest.mark.parametrize("value", NON_FINITE, ids=NON_FINITE_IDS)
def test_refuses_infinity_or_nan_anywhere_in_the_payload(verifier: AccessTokenVerifier, value: float) -> None:
    # Nothing reads iat or an unknown claim, so only the JSON parser can refuse these.
    assert verifier.verify(make_token(claims(extra={"deep": [1.5]}))) is not None
    assert verifier.verify(make_token(claims(iat=value))) is None
    assert verifier.verify(make_token(claims(extra={"deep": [value]}))) is None


@pytest.mark.parametrize("value", NON_FINITE, ids=NON_FINITE_IDS)
def test_refuses_infinity_or_nan_in_the_header(verifier: AccessTokenVerifier, value: float) -> None:
    assert verifier.verify(make_token(claims(), header={"alg": "HS256", "typ": "JWT", "kid": value})) is None


def test_refuses_a_token_without_an_id(verifier: AccessTokenVerifier) -> None:
    assert verifier.verify(make_token(without("id"))) is None


@pytest.mark.parametrize("user_id", ["", "   ", None, 123, ["clx123"]])
def test_refuses_a_token_whose_id_is_not_a_non_blank_string(
    verifier: AccessTokenVerifier, user_id: object
) -> None:
    assert verifier.verify(make_token(claims(id=user_id))) is None


def test_reads_optional_claims_that_are_not_strings_as_absent(verifier: AccessTokenVerifier) -> None:
    token = make_token(claims(email=None, name=42, role=["ADMIN"]))
    assert verifier.verify(token) == Claims(user_id="clx123", email=None, name=None, role=None)


@pytest.mark.parametrize(
    "token", [None, "", "a.b", "!!.@@.##", "...", "a.b.c", "not a token", "é.é.é", "\x00.\x00.\x00"]
)
def test_refuses_garbage(verifier: AccessTokenVerifier, token: str | None) -> None:
    assert verifier.verify(token) is None


def test_refuses_a_wrong_number_of_segments(verifier: AccessTokenVerifier) -> None:
    token = make_token(claims())
    head, body, signature = token.split(".")
    assert verifier.verify(f"{head}.{body}") is None
    assert verifier.verify(f"{token}.{signature}") is None


def test_refuses_a_validly_signed_token_over_8_kib(verifier: AccessTokenVerifier) -> None:
    token = make_token(claims(padding="x" * 8192))
    assert len(token) > 8192
    assert verifier.verify(token) is None


def test_accepts_a_long_token_under_the_limit(verifier: AccessTokenVerifier) -> None:
    assert verifier.verify(make_token(claims(padding="x" * 4096))) is not None


def test_refuses_a_padded_segment(verifier: AccessTokenVerifier) -> None:
    token = make_token(claims())
    assert verifier.verify(token) is not None
    assert verifier.verify(f"{token}=") is None


def test_refuses_a_signature_in_the_standard_base64_alphabet(verifier: AccessTokenVerifier) -> None:
    token = token_with_url_safe_signature()
    head, body, signature = token.split(".")
    standard = signature.replace("-", "+").replace("_", "/")
    assert verifier.verify(token) is not None
    assert verifier.verify(f"{head}.{body}.{standard}") is None


def test_refuses_non_ascii_inside_a_signed_token(verifier: AccessTokenVerifier) -> None:
    head, body, signature = make_token(claims()).split(".")
    assert verifier.verify(f"{head}.{body}é.{signature}") is None
