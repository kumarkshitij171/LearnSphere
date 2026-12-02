"""The Alembic migrations (SYSTEM_DESIGN.md §14): everything in schema `ai`, and the rules the tables keep."""

from collections.abc import AsyncIterator
from uuid import uuid4

import pytest
from sqlalchemy import delete, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool
from testcontainers.community.postgres import PostgresContainer

from ai_service.auth.context import User
from ai_service.db.engine import SessionFactory
from ai_service.db.models import LessonAsset
from ai_service.db.repos import audit, transcripts
from ai_service.db.repos.audit import AuditAction
from ai_service.ingest.types import Chunk
from tests.integration.support import (
    ADMIN_ID,
    COURSE_ID,
    TENANT,
    derived_counts,
    downgrade,
    embedding,
    enqueue,
    execute,
    head_revision,
    migrate,
    ready,
    scalar,
    set_columns,
    version,
)

pytestmark = pytest.mark.integration

PUBLIC_OBJECTS = """
    SELECT 'relation ' || relname FROM pg_class WHERE relnamespace = 'public'::regnamespace
    UNION ALL SELECT 'function ' || proname FROM pg_proc WHERE pronamespace = 'public'::regnamespace
    UNION ALL SELECT 'type ' || typname FROM pg_type WHERE typnamespace = 'public'::regnamespace
    UNION ALL SELECT 'extension ' || extname FROM pg_extension WHERE extnamespace = 'public'::regnamespace
    ORDER BY 1
"""
AI_TABLES = "SELECT table_name::text FROM information_schema.tables WHERE table_schema = 'ai' ORDER BY 1"
AI_FUNCTIONS = "SELECT proname::text FROM pg_proc WHERE pronamespace = 'ai'::regnamespace"
VECTOR_SCHEMA = "SELECT extnamespace::regnamespace::text FROM pg_extension WHERE extname = 'vector'"


async def rows(url: str, sql: str) -> list[object]:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            return list((await connection.execute(text(sql))).scalars())
    finally:
        await engine.dispose()


@pytest.fixture
async def fresh_database(postgres: PostgresContainer) -> AsyncIterator[str]:
    """An empty database of the test's own, to migrate up and down."""
    server = make_url(postgres.get_connection_url())
    name = f"migrations_{uuid4().hex[:12]}"
    admin = create_async_engine(server, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    try:
        async with admin.connect() as connection:
            await connection.execute(text(f'CREATE DATABASE "{name}"'))
        yield server.set(database=name).render_as_string(hide_password=False)
        async with admin.connect() as connection:
            await connection.execute(text(f'DROP DATABASE "{name}" WITH (FORCE)'))
    finally:
        await admin.dispose()


async def test_the_vector_extension_is_installed_in_schema_ai(engine: AsyncEngine) -> None:
    async with engine.connect() as connection:
        assert await connection.scalar(text(VECTOR_SCHEMA)) == "ai"
        assert await connection.scalar(text("SELECT ai.vector_dims('[1,2,3]'::ai.vector)")) == 3


async def test_alembic_keeps_its_version_table_in_schema_ai(engine: AsyncEngine) -> None:
    async with engine.connect() as connection:
        assert await connection.scalar(text("SELECT version_num FROM ai.alembic_version")) == head_revision()
        assert await connection.scalar(text("SELECT to_regclass('public.alembic_version')")) is None


async def test_upgrade_creates_nothing_in_public(fresh_database: str) -> None:
    before = await rows(fresh_database, PUBLIC_OBJECTS)

    await migrate(fresh_database)

    assert await rows(fresh_database, PUBLIC_OBJECTS) == before
    assert await rows(fresh_database, AI_TABLES) == [
        "alembic_version",
        "audit_events",
        "lesson_assets",
        "lesson_chunks",
        "transcript_segments",
    ]


async def test_downgrade_to_base_and_upgrade_again(fresh_database: str) -> None:
    await migrate(fresh_database)
    tables = await rows(fresh_database, AI_TABLES)

    await downgrade(fresh_database, "base")
    assert await rows(fresh_database, AI_TABLES) == ["alembic_version"]
    assert await rows(fresh_database, "SELECT count(*) FROM ai.alembic_version") == [0]
    assert await rows(fresh_database, VECTOR_SCHEMA) == []
    assert await rows(fresh_database, AI_FUNCTIONS) == []

    await migrate(fresh_database)
    assert await rows(fresh_database, AI_TABLES) == tables
    assert await rows(fresh_database, VECTOR_SCHEMA) == ["ai"]
    assert await rows(fresh_database, "SELECT version_num FROM ai.alembic_version") == [head_revision()]


@pytest.mark.parametrize(
    "statement",
    ["UPDATE ai.audit_events SET action = 'TAMPERED'", "DELETE FROM ai.audit_events"],
    ids=["update", "delete"],
)
async def test_audit_events_are_append_only(sessions: SessionFactory, statement: str) -> None:
    async with sessions.begin() as session:
        await audit.record(
            session,
            tenant_id=TENANT,
            actor=User(ADMIN_ID, "ADMIN"),
            action=AuditAction.RECONCILE,
            entity_type="tenant",
            entity_id=TENANT,
            before=None,
            after={"queued": 1},
        )

    with pytest.raises(DBAPIError, match="append-only"):
        await execute(sessions, statement)

    assert await scalar(sessions, "SELECT action FROM ai.audit_events") == "RECONCILE"


async def test_a_chunk_s_full_text_vector_is_generated_from_its_text(sessions: SessionFactory) -> None:
    lesson = version()
    await enqueue(sessions, lesson)
    async with sessions.begin() as session:
        chunk = Chunk(1, 0, 9_000, "Students are learning eigenvalues")
        await transcripts.replace_chunks(session, lesson.key, COURSE_ID, [chunk], [embedding()])

    # English stemming: the generated column matches "learn" against "learning".
    assert await scalar(sessions, "SELECT tsv @@ plainto_tsquery('english', 'learn') FROM ai.lesson_chunks")
    with pytest.raises(DBAPIError, match="can only be updated to DEFAULT"):
        await execute(sessions, "UPDATE ai.lesson_chunks SET tsv = to_tsvector('english', 'other')")


async def test_deleting_an_asset_deletes_its_segments_and_chunks(sessions: SessionFactory) -> None:
    lesson = await ready(sessions)
    assert await derived_counts(sessions, lesson.key) == (3, 1)

    async with sessions.begin() as session:
        await session.execute(
            delete(LessonAsset).where(
                LessonAsset.tenant_id == lesson.key.tenant_id, LessonAsset.video_id == lesson.key.video_id
            )
        )

    assert await derived_counts(sessions, lesson.key) == (0, 0)


async def test_an_unknown_status_is_refused(sessions: SessionFactory) -> None:
    await enqueue(sessions, version())

    with pytest.raises(IntegrityError, match="lesson_assets_status_check"):
        await set_columns(sessions, status="DONE")
