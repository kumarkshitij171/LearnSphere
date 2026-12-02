"""Builders and database helpers shared by the integration suite."""

import asyncio
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from fastapi import FastAPI
from sqlalchemy import func, select, text, update

from ai_service.api_main import create_app
from ai_service.auth.jwt import AccessTokenVerifier
from ai_service.catalogue.access import AccessChecker
from ai_service.catalogue.schemas import CatalogueCourse, CatalogueLesson, FreePreview
from ai_service.config import EMBEDDING_DIM
from ai_service.db.engine import SessionFactory
from ai_service.db.models import AssetStatus, AuditEvent, LessonAsset, LessonChunk, TranscriptSegment
from ai_service.db.repos import assets, transcripts
from ai_service.db.repos.assets import AssetKey, LessonVersion
from ai_service.ingest.chunk import INDEX_VERSION
from ai_service.ingest.types import Chunk, Segment
from ai_service.state import AppState
from tests.factories import SECRET, access_token, make_settings
from tests.integration.fakes import FakeCatalogue

SERVICE_ROOT = Path(__file__).resolve().parents[2]
SETTINGS = make_settings()
TENANT = SETTINGS.default_tenant
EMBED_MODEL = SETTINGS.ai_embed_model

COURSE_ID = "course-1"
INSTRUCTOR_ID = "teacher-1"
STUDENT_ID = "student-1"
ADMIN_ID = "admin-1"
LESSON = "lesson-1"
OWNER = "worker-1"
LEASE = timedelta(minutes=30)
V1 = datetime(2026, 11, 24, 10, 0, tzinfo=UTC)
V2 = V1 + timedelta(hours=1)
DURATION_MS = 60_000

# Confidences a float4 column stores exactly, so read-back segments compare equal.
SEGMENTS = (
    Segment(0, 4_000, "Today we meet eigenvalues.", 0.5),
    Segment(4_000, 9_500, "An eigenvector keeps its direction.", 0.75),
    Segment(9_500, 15_000, "Its length is scaled by the eigenvalue.", 0.875),
)

COURSE = CatalogueCourse(id=COURSE_ID, title="Linear Algebra", is_published=True, instructor_id=INSTRUCTOR_ID)


def key(video_id: str = LESSON, tenant: str = TENANT) -> AssetKey:
    return AssetKey(tenant, video_id)


def version(
    video_id: str = LESSON, at: datetime = V1, *, tenant: str = TENANT, course_id: str = COURSE_ID
) -> LessonVersion:
    return LessonVersion(key(video_id, tenant), course_id, at, f"{video_id}/master.m3u8", DURATION_MS)


def catalogue_lesson(
    video_id: str = LESSON,
    *,
    ready_at: datetime | None = V1,
    status: str = "READY",
    course: CatalogueCourse | None = COURSE,
    free_preview: FreePreview | None = None,
    duration: float | None = DURATION_MS / 1000,
) -> CatalogueLesson:
    return CatalogueLesson(
        video_id=video_id,
        course_id=None if course is None else course.id,
        title=f"Title of {video_id}",
        description="What an eigenvector is",
        status=status,
        hls_master_path=f"{video_id}/master.m3u8",
        ready_at=ready_at,
        duration=duration,
        position=1,
        course=course,
        free_preview=free_preview,
    )


def embedding(value: float = 0.5) -> list[float]:
    return [value] * EMBEDDING_DIM


def bearer(user_id: str, role: str = "STUDENT") -> dict[str, str]:
    return {"Authorization": f"Bearer {access_token(user_id, role)}"}


def error_code(response: httpx.Response) -> str:
    """The code in the service's one error shape, `{ success: false, error, message }`."""
    body = response.json()
    assert body["success"] is False
    assert isinstance(body["message"], str)
    return str(body["error"])


def build_app(sessions: SessionFactory, catalogue: FakeCatalogue) -> FastAPI:
    """The api on the real database and a fake catalogue; a pre-built state skips the lifespan."""
    state = AppState(
        settings=SETTINGS,
        verifier=AccessTokenVerifier(SECRET),
        catalogue=catalogue,
        access=AccessChecker(catalogue),
        sessions=sessions,
    )
    return create_app(SETTINGS, state=state)


def alembic_config(url: str) -> Config:
    config = Config(str(SERVICE_ROOT / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    config.attributes["configure_logging"] = False
    return config


def head_revision() -> str | None:
    return ScriptDirectory.from_config(alembic_config("postgresql+asyncpg://unused")).get_current_head()


# migrations/env.py calls asyncio.run, which cannot run on the test loop's thread.
async def migrate(url: str, revision: str = "head") -> None:
    await asyncio.to_thread(command.upgrade, alembic_config(url), revision)


async def downgrade(url: str, revision: str) -> None:
    await asyncio.to_thread(command.downgrade, alembic_config(url), revision)


async def enqueue(sessions: SessionFactory, lesson: LessonVersion, *, revive: bool = False) -> bool:
    async with sessions.begin() as session:
        return await assets.enqueue_version(session, lesson, revive=revive)


async def claim(sessions: SessionFactory, owner: str = OWNER, lease: timedelta = LEASE) -> LessonAsset | None:
    async with sessions.begin() as session:
        return await assets.claim_next(session, owner, lease)


async def fetch(sessions: SessionFactory, video_id: str = LESSON, tenant: str = TENANT) -> LessonAsset:
    async with sessions() as session:
        row = await assets.get(session, key(video_id, tenant))
    assert row is not None, f"no asset for {video_id}"
    return row


async def set_columns(
    sessions: SessionFactory, video_id: str = LESSON, tenant: str = TENANT, **values: Any
) -> None:
    """Put an asset in a state directly, as a crash or another worker would leave it."""
    async with sessions.begin() as session:
        await session.execute(
            update(LessonAsset)
            .where(LessonAsset.tenant_id == tenant, LessonAsset.video_id == video_id)
            .values(**values)
        )


async def add_transcript(
    sessions: SessionFactory, lesson: LessonVersion, segments: Sequence[Segment] = SEGMENTS
) -> None:
    """Segments and one search chunk, as finished TRANSCRIBE and INDEX stages leave them."""
    chunk = Chunk(1, segments[0].start_ms, segments[-1].end_ms, " ".join(s.text for s in segments))
    async with sessions.begin() as session:
        await transcripts.replace_segments(session, lesson.key, segments)
        await transcripts.replace_chunks(session, lesson.key, lesson.course_id, [chunk], [embedding()])


async def ready(
    sessions: SessionFactory,
    video_id: str = LESSON,
    at: datetime = V1,
    *,
    tenant: str = TENANT,
    course_id: str = COURSE_ID,
    index_version: int | None = INDEX_VERSION,
    embedding_model: str | None = EMBED_MODEL,
) -> LessonVersion:
    """A lesson ingestion has finished: READY, with its transcript and its index."""
    lesson = version(video_id, at, tenant=tenant, course_id=course_id)
    await enqueue(sessions, lesson)
    await add_transcript(sessions, lesson)
    await set_columns(
        sessions,
        video_id,
        tenant,
        status=AssetStatus.READY,
        transcript_at=func.now(),
        indexed_at=func.now(),
        index_version=index_version,
        embedding_model=embedding_model,
    )
    return lesson


async def tombstone(sessions: SessionFactory, video_id: str = LESSON, at: datetime = V1) -> LessonVersion:
    """A lesson READY at `at`, then removed: its row stays, REMOVED at that version."""
    lesson = await ready(sessions, video_id, at)
    async with sessions.begin() as session:
        assert await assets.remove_if_not_newer(session, lesson.key, at)
    return lesson


async def derived_counts(sessions: SessionFactory, lesson_key: AssetKey) -> tuple[int, int]:
    """How many transcript segments and search chunks the lesson has."""
    async with sessions() as session:
        segments = await session.scalar(
            select(func.count())
            .select_from(TranscriptSegment)
            .where(
                TranscriptSegment.tenant_id == lesson_key.tenant_id,
                TranscriptSegment.video_id == lesson_key.video_id,
            )
        )
        chunks = await session.scalar(
            select(func.count())
            .select_from(LessonChunk)
            .where(LessonChunk.tenant_id == lesson_key.tenant_id, LessonChunk.video_id == lesson_key.video_id)
        )
    return segments or 0, chunks or 0


async def audit_rows(sessions: SessionFactory) -> list[AuditEvent]:
    async with sessions() as session:
        return list((await session.scalars(select(AuditEvent).order_by(AuditEvent.id))).all())


async def execute(sessions: SessionFactory, sql: str) -> None:
    async with sessions.begin() as session:
        await session.execute(text(sql))


async def scalar(sessions: SessionFactory, sql: str, **params: Any) -> Any:
    async with sessions() as session:
        return await session.scalar(text(sql), params)
