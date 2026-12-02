from datetime import datetime
from enum import StrEnum
from typing import Any, ClassVar

from sqlalchemy import REAL, BigInteger, DateTime, ForeignKeyConstraint, MetaData, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

SCHEMA = "ai"


class Base(DeclarativeBase):
    metadata = MetaData(schema=SCHEMA)
    type_annotation_map: ClassVar[dict[Any, Any]] = {str: Text(), datetime: DateTime(timezone=True)}


class AssetStatus(StrEnum):
    PENDING = "PENDING"
    PROCESSING = "PROCESSING"
    READY = "READY"
    NO_AUDIO = "NO_AUDIO"
    FAILED = "FAILED"
    REMOVED = "REMOVED"


class AssetErrorCode(StrEnum):
    SOURCE_MISSING = "SOURCE_MISSING"
    CORRUPT_MEDIA = "CORRUPT_MEDIA"
    GAVE_UP = "GAVE_UP"


class LessonAsset(Base):
    """One lesson version's ingestion state. `source_version` is the backend's `readyAt` (D2)."""

    __tablename__ = "lesson_assets"

    tenant_id: Mapped[str] = mapped_column(primary_key=True)
    video_id: Mapped[str] = mapped_column(primary_key=True)
    course_id: Mapped[str]
    source_version: Mapped[datetime]
    hls_master_path: Mapped[str | None]
    duration_ms: Mapped[int | None]
    status: Mapped[str]
    queued_at: Mapped[datetime | None]
    transcript_at: Mapped[datetime | None]
    indexed_at: Mapped[datetime | None]
    generated_at: Mapped[datetime | None]
    index_version: Mapped[int | None]
    embedding_model: Mapped[str | None]
    attempts: Mapped[int] = mapped_column(server_default="0")
    next_attempt_at: Mapped[datetime | None]
    lease_owner: Mapped[str | None]
    lease_until: Mapped[datetime | None]
    error_code: Mapped[str | None]
    error_message: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())


class TranscriptSegment(Base):
    __tablename__ = "transcript_segments"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "video_id"],
            [f"{SCHEMA}.lesson_assets.tenant_id", f"{SCHEMA}.lesson_assets.video_id"],
            ondelete="CASCADE",
        ),
    )

    tenant_id: Mapped[str] = mapped_column(primary_key=True)
    video_id: Mapped[str] = mapped_column(primary_key=True)
    seq: Mapped[int] = mapped_column(primary_key=True)
    start_ms: Mapped[int]
    end_ms: Mapped[int]
    text: Mapped[str]
    confidence: Mapped[float | None] = mapped_column(REAL)


class LessonChunk(Base):
    """A search passage. Its generated `tsv` and its `embedding` (ai.vector) are handled in SQL
    (`repos/transcripts.py`), so they are not mapped here."""

    __tablename__ = "lesson_chunks"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    tenant_id: Mapped[str]
    course_id: Mapped[str]
    video_id: Mapped[str]
    seq: Mapped[int]
    start_ms: Mapped[int]
    end_ms: Mapped[int]
    text: Mapped[str]


class AuditEvent(Base):
    """Append-only (a trigger refuses UPDATE and DELETE); written in the transaction it describes."""

    __tablename__ = "audit_events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    tenant_id: Mapped[str]
    actor_id: Mapped[str]
    actor_role: Mapped[str | None]
    action: Mapped[str]
    entity_type: Mapped[str]
    entity_id: Mapped[str]
    before: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    after: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
