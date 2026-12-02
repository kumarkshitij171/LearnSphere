"""One pgvector Postgres per session, migrated with Alembic; every test starts on empty `ai` tables."""

import os
from collections.abc import AsyncIterator, Iterator

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from testcontainers.community.postgres import PostgresContainer
from testcontainers.core.config import testcontainers_config
from testcontainers.core.docker_client import DockerClient

from ai_service.db.engine import SessionFactory, create_engine, session_factory
from tests.integration.fakes import FakeCatalogue
from tests.integration.support import build_app, migrate

# The image docker-compose.yml runs, so the suite tests the Postgres the service meets.
IMAGE = "pgvector/pgvector:pg15-trixie"
TABLES = ("ai.audit_events", "ai.lesson_chunks", "ai.transcript_segments", "ai.lesson_assets")

# The session fixture removes its own container, so Ryuk (another container, another image) is opt-in.
if "TESTCONTAINERS_RYUK_DISABLED" not in os.environ:
    testcontainers_config.ryuk_disabled = True


def _docker_reachable() -> bool:
    try:
        DockerClient().client.ping()
    except Exception:
        return False
    return True


@pytest.fixture(scope="session")
def postgres() -> Iterator[PostgresContainer]:
    if not _docker_reachable():
        pytest.skip("Docker is not reachable; the integration tests need it")
    with PostgresContainer(
        IMAGE, username="ai", password="ai", dbname="ai_test", driver="asyncpg"
    ) as container:
        yield container


@pytest.fixture(scope="session")
async def database_url(postgres: PostgresContainer) -> str:
    url = postgres.get_connection_url()
    await migrate(url)
    return url


@pytest.fixture(scope="session")
async def engine(database_url: str) -> AsyncIterator[AsyncEngine]:
    engine = create_engine(database_url)
    yield engine
    await engine.dispose()


@pytest.fixture(scope="session")
def sessions(engine: AsyncEngine) -> SessionFactory:
    return session_factory(engine)


@pytest.fixture(autouse=True)
async def _empty_tables(engine: AsyncEngine) -> None:
    # TRUNCATE passes the audit trigger, which refuses only row UPDATE and DELETE.
    async with engine.begin() as connection:
        await connection.execute(text(f"TRUNCATE {', '.join(TABLES)} RESTART IDENTITY"))


@pytest.fixture
def catalogue() -> FakeCatalogue:
    return FakeCatalogue()


@pytest.fixture
async def client(sessions: SessionFactory, catalogue: FakeCatalogue) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=build_app(sessions, catalogue))
    async with httpx.AsyncClient(transport=transport, base_url="http://ai.test") as client:
        yield client
