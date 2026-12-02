"""X-Tenant-Id (SYSTEM_DESIGN.md §11.1): one tenant is served, and a request naming another is refused
before it reads the catalogue or writes a row."""

import httpx
import pytest

from ai_service.db.engine import SessionFactory
from tests.integration.fakes import FakeCatalogue
from tests.integration.support import (
    ADMIN_ID,
    COURSE_ID,
    LESSON,
    TENANT,
    audit_rows,
    bearer,
    catalogue_lesson,
    error_code,
    scalar,
)

pytestmark = pytest.mark.integration

TRANSCRIPT = f"/api/v1/ai/lessons/{LESSON}/transcript"
FOREIGN_TENANTS = ["acme", TENANT.upper(), f"{TENANT}-2"]


async def tenants_with_assets(sessions: SessionFactory) -> list[str]:
    tenants = await scalar(sessions, "SELECT array_agg(DISTINCT tenant_id) FROM ai.lesson_assets")
    return [] if tenants is None else list(tenants)


@pytest.mark.parametrize("tenant", FOREIGN_TENANTS)
async def test_a_foreign_tenant_cannot_queue_the_free_lesson(
    client: httpx.AsyncClient, catalogue: FakeCatalogue, sessions: SessionFactory, tenant: str
) -> None:
    catalogue.add(catalogue_lesson(free_preview="ANYONE"))

    response = await client.get(TRANSCRIPT, headers={"X-Tenant-Id": tenant})

    assert (response.status_code, error_code(response)) == (400, "VALIDATION")
    assert catalogue.lookups == []
    assert await tenants_with_assets(sessions) == []


async def test_only_the_served_tenant_ever_gets_an_asset(
    client: httpx.AsyncClient, catalogue: FakeCatalogue, sessions: SessionFactory
) -> None:
    catalogue.add(catalogue_lesson(free_preview="ANYONE"))

    statuses = [
        (await client.get(TRANSCRIPT, headers={"X-Tenant-Id": tenant})).status_code
        for tenant in [*FOREIGN_TENANTS, TENANT]
    ]

    assert statuses == [400, 400, 400, 200]
    assert await tenants_with_assets(sessions) == [TENANT]
    assert catalogue.lookups == [LESSON]


@pytest.mark.parametrize(
    ("method", "url"),
    [
        ("GET", TRANSCRIPT),
        ("GET", f"/api/v1/ai/courses/{COURSE_ID}/lessons/status"),
        ("GET", "/api/v1/ai/admin/overview"),
        ("POST", f"/api/v1/ai/admin/lessons/{LESSON}/reprocess"),
        ("POST", "/api/v1/ai/admin/reconcile"),
    ],
    ids=["transcript", "course-status", "overview", "reprocess", "reconcile"],
)
async def test_every_route_refuses_a_foreign_tenant_even_to_an_admin(
    client: httpx.AsyncClient, catalogue: FakeCatalogue, sessions: SessionFactory, method: str, url: str
) -> None:
    headers = {**bearer(ADMIN_ID, "ADMIN"), "X-Tenant-Id": "acme"}

    response = await client.request(method, url, headers=headers)

    assert (response.status_code, error_code(response)) == (400, "VALIDATION")
    assert (catalogue.lookups, catalogue.cursors) == ([], [])
    assert await audit_rows(sessions) == []
