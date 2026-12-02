from collections.abc import Sequence

from sqlalchemy import delete, insert, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from ai_service.db.models import SCHEMA, LessonChunk, TranscriptSegment
from ai_service.db.repos.assets import AssetKey
from ai_service.ingest.types import Chunk, Segment

MAX_SEGMENTS = 20_000

# The embedding goes in as text and is cast in SQL, so the driver needs no codec for ai.vector.
_INSERT_CHUNK = text(
    f"INSERT INTO {SCHEMA}.lesson_chunks "
    "(tenant_id, course_id, video_id, seq, start_ms, end_ms, text, embedding) "
    "VALUES (:tenant_id, :course_id, :video_id, :seq, :start_ms, :end_ms, :text, "
    f"CAST(CAST(:embedding AS text) AS {SCHEMA}.vector))"
)


async def replace_segments(session: AsyncSession, key: AssetKey, segments: Sequence[Segment]) -> None:
    await session.execute(
        delete(TranscriptSegment).where(
            TranscriptSegment.tenant_id == key.tenant_id, TranscriptSegment.video_id == key.video_id
        )
    )
    if not segments:
        return
    rows = [
        {
            "tenant_id": key.tenant_id,
            "video_id": key.video_id,
            "seq": seq,
            "start_ms": segment.start_ms,
            "end_ms": segment.end_ms,
            "text": segment.text,
            "confidence": segment.confidence,
        }
        for seq, segment in enumerate(segments, start=1)
    ]
    await session.execute(insert(TranscriptSegment), rows)


async def list_segments(session: AsyncSession, key: AssetKey) -> list[Segment]:
    stmt = (
        select(TranscriptSegment)
        .where(TranscriptSegment.tenant_id == key.tenant_id, TranscriptSegment.video_id == key.video_id)
        .order_by(TranscriptSegment.seq)
        .limit(MAX_SEGMENTS)
    )
    return [
        Segment(row.start_ms, row.end_ms, row.text, row.confidence)
        for row in (await session.scalars(stmt)).all()
    ]


async def replace_chunks(
    session: AsyncSession,
    key: AssetKey,
    course_id: str,
    chunks: Sequence[Chunk],
    embeddings: Sequence[Sequence[float]],
) -> None:
    if len(chunks) != len(embeddings):
        raise ValueError(f"{len(chunks)} chunks but {len(embeddings)} embeddings")
    await session.execute(
        delete(LessonChunk).where(
            LessonChunk.tenant_id == key.tenant_id, LessonChunk.video_id == key.video_id
        )
    )
    if not chunks:
        return
    rows = [
        {
            "tenant_id": key.tenant_id,
            "course_id": course_id,
            "video_id": key.video_id,
            "seq": chunk.seq,
            "start_ms": chunk.start_ms,
            "end_ms": chunk.end_ms,
            "text": chunk.text,
            "embedding": vector_literal(embedding),
        }
        for chunk, embedding in zip(chunks, embeddings, strict=True)
    ]
    await session.execute(_INSERT_CHUNK, rows)


def vector_literal(values: Sequence[float]) -> str:
    return "[" + ",".join(format(value, ".7g") for value in values) + "]"
