"""auth/deps.py: who is calling, from the Bearer header or the access_token cookie (§11.1)."""

from collections.abc import Callable

import httpx
import pytest

from tests.factories import access_token, make_settings
from tests.unit.fakes import make_app_state
from tests.unit.tiny_app import build_app

EXPIRED = {"success": False, "error": "AUTH", "message": "Your session has expired. Please sign in again."}
MALFORMED = {
    "success": False,
    "error": "AUTH",
    "message": "The Authorization header must be 'Bearer <token>'",
}
BAD_TENANT = {
    "success": False,
    "error": "VALIDATION",
    "message": "X-Tenant-Id names a tenant this service does not serve",
}


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def cookie(token: str) -> dict[str, str]:
    return {"Cookie": f"access_token={token}"}


async def test_no_token_is_anonymous_on_the_default_tenant(client: httpx.AsyncClient) -> None:
    response = await client.get("/context")
    assert response.status_code == 200
    assert response.json() == {"tenant": "learnsphere", "user": None}


async def test_a_bearer_token_names_the_user(client: httpx.AsyncClient) -> None:
    response = await client.get("/context", headers=bearer(access_token("user-1", "INSTRUCTOR")))
    assert response.json()["user"] == {"id": "user-1", "role": "INSTRUCTOR", "name": "Test User"}


async def test_the_access_token_cookie_names_the_user(client: httpx.AsyncClient) -> None:
    response = await client.get("/context", headers=cookie(access_token("user-2")))
    assert response.json()["user"] == {"id": "user-2", "role": "STUDENT", "name": "Test User"}


async def test_the_bearer_header_wins_over_the_cookie(client: httpx.AsyncClient) -> None:
    headers = {**bearer(access_token("from-header")), **cookie(access_token("from-cookie"))}
    response = await client.get("/context", headers=headers)
    assert response.json()["user"]["id"] == "from-header"


async def test_a_bad_bearer_token_does_not_fall_back_to_the_cookie(client: httpx.AsyncClient) -> None:
    headers = {**bearer("not.a.token"), **cookie(access_token("from-cookie"))}
    response = await client.get("/context", headers=headers)
    assert response.status_code == 401
    assert response.json() == EXPIRED


async def test_the_bearer_scheme_is_case_insensitive(client: httpx.AsyncClient) -> None:
    response = await client.get("/context", headers={"Authorization": f"bearer {access_token('user-1')}"})
    assert response.json()["user"]["id"] == "user-1"


@pytest.mark.parametrize("header", ["Basic dXNlcjpwYXNz", "Bearer", "Bearer    ", "Token abc", "abc.def.ghi"])
async def test_a_malformed_authorization_header_is_401(client: httpx.AsyncClient, header: str) -> None:
    response = await client.get("/context", headers={"Authorization": header})
    assert response.status_code == 401
    assert response.json() == MALFORMED


@pytest.mark.parametrize(
    "token",
    [access_token(ttl=-60), access_token(secret="another-secret"), "not.a.token"],
    ids=["expired", "wrong-secret", "garbage"],
)
@pytest.mark.parametrize("carrier", [bearer, cookie], ids=["bearer", "cookie"])
async def test_an_invalid_or_expired_token_is_401_so_the_browser_refreshes(
    client: httpx.AsyncClient, token: str, carrier: Callable[[str], dict[str, str]]
) -> None:
    response = await client.get("/context", headers=carrier(token))
    assert response.status_code == 401
    assert response.json() == EXPIRED


async def test_an_empty_cookie_is_anonymous(client: httpx.AsyncClient) -> None:
    response = await client.get("/context", headers={"Cookie": "access_token="})
    assert response.status_code == 200
    assert response.json()["user"] is None


async def test_the_served_tenant_named_in_the_header_is_used(client: httpx.AsyncClient) -> None:
    response = await client.get("/context", headers={"X-Tenant-Id": "learnsphere"})
    assert response.status_code == 200
    assert response.json() == {"tenant": "learnsphere", "user": None}


@pytest.mark.parametrize(
    "tenant", ["acme", "", "Acme", "LearnSphere", "LEARNSPHERE", "learnsphere-2", "a" * 64, "a" * 65]
)
async def test_any_other_tenant_is_400(client: httpx.AsyncClient, tenant: str) -> None:
    response = await client.get("/context", headers={"X-Tenant-Id": tenant})
    assert response.status_code == 400
    assert response.json() == BAD_TENANT


async def test_a_signed_in_caller_cannot_name_another_tenant(client: httpx.AsyncClient) -> None:
    response = await client.get("/me", headers={**bearer(access_token("user-1")), "X-Tenant-Id": "acme"})
    assert response.status_code == 400
    assert response.json() == BAD_TENANT


async def test_the_served_tenant_is_the_configured_one() -> None:
    app = build_app(make_app_state(settings=make_settings(default_tenant="acme")))
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://ai.test") as client:
        assert (await client.get("/context")).json()["tenant"] == "acme"
        assert (await client.get("/context", headers={"X-Tenant-Id": "acme"})).json()["tenant"] == "acme"
        assert (await client.get("/context", headers={"X-Tenant-Id": "learnsphere"})).json() == BAD_TENANT


async def test_user_context_asks_an_anonymous_caller_to_sign_in(client: httpx.AsyncClient) -> None:
    response = await client.get("/me")
    assert response.status_code == 401
    assert response.json() == {"success": False, "error": "AUTH", "message": "Please sign in."}


async def test_user_context_carries_the_tenant_and_the_user(client: httpx.AsyncClient) -> None:
    headers = {**bearer(access_token("user-1")), "X-Tenant-Id": "learnsphere"}
    response = await client.get("/me", headers=headers)
    assert response.json() == {"tenant": "learnsphere", "id": "user-1"}


@pytest.mark.parametrize("role", ["STUDENT", "INSTRUCTOR"])
async def test_admin_context_refuses_anyone_but_an_admin(client: httpx.AsyncClient, role: str) -> None:
    response = await client.get("/admin", headers=bearer(access_token("user-1", role)))
    assert response.status_code == 403
    assert response.json() == {
        "success": False,
        "error": "FORBIDDEN",
        "message": "Only an admin can do this.",
    }


async def test_admin_context_admits_an_admin(client: httpx.AsyncClient) -> None:
    response = await client.get("/admin", headers=bearer(access_token("admin-1", "ADMIN")))
    assert response.status_code == 200
    assert response.json() == {"id": "admin-1"}


async def test_admin_context_asks_an_anonymous_caller_to_sign_in(client: httpx.AsyncClient) -> None:
    response = await client.get("/admin")
    assert response.status_code == 401
