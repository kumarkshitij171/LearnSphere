"""GET /health (liveness) and GET /ready (readiness: Postgres answers)."""

import httpx
import pytest

from ai_service.db.engine import create_engine, session_factory
from tests.integration.fakes import FakeCatalogue
from tests.integration.support import build_app

pytestmark = pytest.mark.integration


async def test_health_answers_ok(client: httpx.AsyncClient) -> None:
    response = await client.get("/api/v1/ai/health")

    assert (response.status_code, response.json()) == (200, {"status": "ok"})


async def test_ready_answers_ready_while_postgres_answers(client: httpx.AsyncClient) -> None:
    response = await client.get("/api/v1/ai/ready")

    assert (response.status_code, response.json()) == (200, {"status": "ready"})


async def test_ready_is_503_while_postgres_is_unreachable(catalogue: FakeCatalogue) -> None:
    # Port 1 refuses at once, so the probe fails without waiting on a timeout.
    engine = create_engine("postgresql+asyncpg://nobody:nothing@127.0.0.1:1/nothing")
    try:
        transport = httpx.ASGITransport(app=build_app(session_factory(engine), catalogue))
        async with httpx.AsyncClient(transport=transport, base_url="http://ai.test") as client:
            response = await client.get("/api/v1/ai/ready")
    finally:
        await engine.dispose()

    assert (response.status_code, response.json()) == (503, {"status": "unavailable"})
