"""Transcript segments, search chunks with their embeddings, and the audit log."""

from collections.abc import Sequence

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from ai_service.auth.context import User
from ai_service.config import EMBEDDING_DIM
from ai_service.db.engine import SessionFactory
from ai_service.db.models import AssetStatus
from ai_service.db.repos import audit, transcripts
from ai_service.db.repos.assets import LessonVersion
from ai_service.db.repos.audit import AuditAction
from ai_service.ingest.types import Chunk, Segment
from tests.integration.support import (
    ADMIN_ID,
    COURSE_ID,
    LESSON,
    SEGMENTS,
    TENANT,
    audit_rows,
    embedding,
    enqueue,
    execute,
    scalar,
    version,
)

pytestmark = pytest.mark.integration

CHUNKS = (
    Chunk(1, 0, 9_500, "Today we meet eigenvalues. An eigenvector keeps its direction."),
    Chunk(2, 4_000, 15_000, "An eigenvector keeps its direction. Its length is scaled by the eigenvalue."),
)


@pytest.fixture
async def lesson(sessions: SessionFactory) -> LessonVersion:
    lesson = version()
    await enqueue(sessions, lesson)
    return lesson


async def store_segments(
    sessions: SessionFactory, lesson: LessonVersion, segments: Sequence[Segment]
) -> None:
    async with sessions.begin() as session:
        await transcripts.replace_segments(session, lesson.key, segments)


async def listed(sessions: SessionFactory, lesson: LessonVersion) -> list[Segment]:
    async with sessions() as session:
        return await transcripts.list_segments(session, lesson.key)


async def store_chunks(
    sessions: SessionFactory,
    lesson: LessonVersion,
    chunks: Sequence[Chunk],
    embeddings: Sequence[Sequence[float]],
) -> None:
    async with sessions.begin() as session:
        await transcripts.replace_chunks(session, lesson.key, lesson.course_id, chunks, embeddings)


def parse_vector(literal: str) -> list[float]:
    return [float(value) for value in literal.strip("[]").split(",")]


async def test_segments_are_numbered_from_one_and_listed_in_order(
    sessions: SessionFactory, lesson: LessonVersion
) -> None:
    await store_segments(sessions, lesson, SEGMENTS)
    # An updated row moves to the end of the heap, so only the ORDER BY keeps the list in order.
    await execute(sessions, "UPDATE ai.transcript_segments SET text = text WHERE seq = 1")

    assert await listed(sessions, lesson) == list(SEGMENTS)
    assert await scalar(sessions, "SELECT array_agg(seq ORDER BY start_ms) FROM ai.transcript_segments") == [
        1,
        2,
        3,
    ]


async def test_replacing_segments_drops_the_previous_ones(
    sessions: SessionFactory, lesson: LessonVersion
) -> None:
    other = version("lesson-2")
    await enqueue(sessions, other)
    await store_segments(sessions, other, SEGMENTS)
    await store_segments(sessions, lesson, SEGMENTS)

    await store_segments(sessions, lesson, SEGMENTS[:1])
    assert await listed(sessions, lesson) == [SEGMENTS[0]]

    await store_segments(sessions, lesson, [])
    assert await listed(sessions, lesson) == []
    assert await listed(sessions, other) == list(SEGMENTS)


async def test_chunks_are_stored_with_their_384_dimension_embeddings(
    sessions: SessionFactory, lesson: LessonVersion
) -> None:
    await store_chunks(sessions, lesson, CHUNKS, [embedding(0.25), embedding(-0.75)])

    async with sessions() as session:
        stored = (
            await session.execute(
                text(
                    "SELECT seq, course_id, start_ms, end_ms, text, ai.vector_dims(embedding), "
                    "embedding::text FROM ai.lesson_chunks WHERE video_id = :video ORDER BY seq"
                ),
                {"video": LESSON},
            )
        ).all()

    assert [tuple(row[:5]) for row in stored] == [
        (chunk.seq, COURSE_ID, chunk.start_ms, chunk.end_ms, chunk.text) for chunk in CHUNKS
    ]
    assert [row[5] for row in stored] == [EMBEDDING_DIM, EMBEDDING_DIM]
    assert [parse_vector(row[6]) for row in stored] == [embedding(0.25), embedding(-0.75)]


async def test_replacing_chunks_drops_the_previous_ones(
    sessions: SessionFactory, lesson: LessonVersion
) -> None:
    await store_chunks(sessions, lesson, CHUNKS, [embedding(), embedding()])

    await store_chunks(sessions, lesson, CHUNKS[:1], [embedding()])
    assert await scalar(sessions, "SELECT array_agg(seq) FROM ai.lesson_chunks") == [1]

    await store_chunks(sessions, lesson, [], [])
    assert await scalar(sessions, "SELECT count(*) FROM ai.lesson_chunks") == 0


async def test_chunks_and_embeddings_must_pair_up(sessions: SessionFactory, lesson: LessonVersion) -> None:
    await store_chunks(sessions, lesson, CHUNKS, [embedding(), embedding()])

    with pytest.raises(ValueError, match="2 chunks but 1 embeddings"):
        await store_chunks(sessions, lesson, CHUNKS, [embedding()])

    assert await scalar(sessions, "SELECT count(*) FROM ai.lesson_chunks") == len(CHUNKS)


async def test_an_embedding_of_another_width_is_refused_by_the_column(
    sessions: SessionFactory, lesson: LessonVersion
) -> None:
    with pytest.raises(DBAPIError, match=f"expected {EMBEDDING_DIM} dimensions, not 3"):
        await store_chunks(sessions, lesson, CHUNKS[:1], [[0.25, 0.5, 0.75]])


async def test_an_audit_record_keeps_who_did_what_and_from_what_to_what(sessions: SessionFactory) -> None:
    async with sessions.begin() as session:
        await audit.record(
            session,
            tenant_id=TENANT,
            actor=User(ADMIN_ID, "ADMIN", "Ada Admin"),
            action=AuditAction.LESSON_REPROCESS,
            entity_type="lesson_asset",
            entity_id=LESSON,
            before={"status": AssetStatus.FAILED, "errorCode": "CORRUPT_MEDIA", "attempts": 2},
            after={"status": AssetStatus.PENDING, "errorCode": None, "attempts": 0},
        )

    [row] = await audit_rows(sessions)
    assert (row.tenant_id, row.actor_id, row.actor_role, row.action) == (
        TENANT,
        ADMIN_ID,
        "ADMIN",
        AuditAction.LESSON_REPROCESS,
    )
    assert (row.entity_type, row.entity_id) == ("lesson_asset", LESSON)
    assert row.before == {"status": "FAILED", "errorCode": "CORRUPT_MEDIA", "attempts": 2}
    assert row.after == {"status": "PENDING", "errorCode": None, "attempts": 0}
    assert row.created_at is not None
