"""Schema `ai` and pgvector; lesson ingestion, transcripts, search chunks and the audit log (Phase 1)

Revision ID: 0001
Revises:
Create Date: 2026-12-02
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("CREATE SCHEMA IF NOT EXISTS ai")
    # Into schema `ai`, so nothing lands in `public`, which Prisma manages (D8).
    op.execute("CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA ai")

    op.execute(
        """
        CREATE TABLE ai.lesson_assets (
            tenant_id        text        NOT NULL,
            video_id         text        NOT NULL,
            course_id        text        NOT NULL,
            source_version   timestamptz NOT NULL,
            hls_master_path  text,
            duration_ms      integer,
            status           text        NOT NULL
                CHECK (status IN ('PENDING', 'PROCESSING', 'READY', 'NO_AUDIO', 'FAILED', 'REMOVED')),
            queued_at        timestamptz,
            transcript_at    timestamptz,
            indexed_at       timestamptz,
            generated_at     timestamptz,
            index_version    integer,
            embedding_model  text,
            attempts         integer     NOT NULL DEFAULT 0,
            next_attempt_at  timestamptz,
            lease_owner      text,
            lease_until      timestamptz,
            error_code       text,
            error_message    text,
            created_at       timestamptz NOT NULL DEFAULT now(),
            updated_at       timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (tenant_id, video_id)
        )
        """
    )
    op.execute("CREATE INDEX lesson_assets_queue_idx ON ai.lesson_assets (status, next_attempt_at)")
    op.execute("CREATE INDEX lesson_assets_course_idx ON ai.lesson_assets (tenant_id, course_id)")

    op.execute(
        """
        CREATE TABLE ai.transcript_segments (
            tenant_id   text    NOT NULL,
            video_id    text    NOT NULL,
            seq         integer NOT NULL,
            start_ms    integer NOT NULL,
            end_ms      integer NOT NULL,
            text        text    NOT NULL,
            confidence  real,
            PRIMARY KEY (tenant_id, video_id, seq),
            FOREIGN KEY (tenant_id, video_id)
                REFERENCES ai.lesson_assets (tenant_id, video_id) ON DELETE CASCADE
        )
        """
    )

    # No vector index: every search is inside one course, so an exact scan is fast and misses nothing (D11).
    op.execute(
        """
        CREATE TABLE ai.lesson_chunks (
            id         bigserial PRIMARY KEY,
            tenant_id  text      NOT NULL,
            course_id  text      NOT NULL,
            video_id   text      NOT NULL,
            seq        integer   NOT NULL,
            start_ms   integer   NOT NULL,
            end_ms     integer   NOT NULL,
            text       text      NOT NULL,
            tsv        tsvector  GENERATED ALWAYS AS (to_tsvector('english', text)) STORED,
            embedding  ai.vector(384) NOT NULL,
            UNIQUE (tenant_id, video_id, seq),
            FOREIGN KEY (tenant_id, video_id)
                REFERENCES ai.lesson_assets (tenant_id, video_id) ON DELETE CASCADE
        )
        """
    )
    op.execute("CREATE INDEX lesson_chunks_tsv_idx ON ai.lesson_chunks USING gin (tsv)")
    op.execute("CREATE INDEX lesson_chunks_course_idx ON ai.lesson_chunks (tenant_id, course_id)")

    op.execute(
        """
        CREATE TABLE ai.audit_events (
            id           bigserial   PRIMARY KEY,
            tenant_id    text        NOT NULL,
            actor_id     text        NOT NULL,
            actor_role   text,
            action       text        NOT NULL,
            entity_type  text        NOT NULL,
            entity_id    text        NOT NULL,
            before       jsonb,
            after        jsonb,
            created_at   timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        "CREATE INDEX audit_events_entity_idx "
        "ON ai.audit_events (tenant_id, entity_type, entity_id, created_at DESC)"
    )
    op.execute(
        """
        CREATE FUNCTION ai.audit_events_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'ai.audit_events is append-only';
        END
        $$
        """
    )
    op.execute(
        "CREATE TRIGGER audit_events_append_only BEFORE UPDATE OR DELETE ON ai.audit_events "
        "FOR EACH ROW EXECUTE FUNCTION ai.audit_events_append_only()"
    )


def downgrade() -> None:
    op.execute("DROP TABLE ai.audit_events")
    op.execute("DROP FUNCTION ai.audit_events_append_only()")
    op.execute("DROP TABLE ai.lesson_chunks")
    op.execute("DROP TABLE ai.transcript_segments")
    op.execute("DROP TABLE ai.lesson_assets")
    op.execute("DROP EXTENSION vector")
