"""Ingestion state of each lesson version: the job queue lives in this table (D3)."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import ColumnElement, and_, delete, func, or_, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from ai_service.db.models import AssetStatus, LessonAsset, LessonChunk, TranscriptSegment

COURSE_LESSONS_MAX = 1000
FAILED_LIST_MAX = 50
LIVE_ASSETS_MAX = 100_000


@dataclass(frozen=True, slots=True)
class AssetKey:
    tenant_id: str
    video_id: str


@dataclass(frozen=True, slots=True)
class LessonVersion:
    key: AssetKey
    course_id: str
    source_version: datetime
    hls_master_path: str | None
    duration_ms: int | None


# A version queued from scratch: every stage runs again.
_FRESH: dict[str, Any] = {
    "status": AssetStatus.PENDING,
    "queued_at": func.now(),
    "attempts": 0,
    "next_attempt_at": None,
    "lease_owner": None,
    "lease_until": None,
    "error_code": None,
    "error_message": None,
    "transcript_at": None,
    "indexed_at": None,
    "generated_at": None,
    "index_version": None,
    "embedding_model": None,
    "updated_at": func.now(),
}
_NO_LEASE: dict[str, Any] = {"lease_owner": None, "lease_until": None, "next_attempt_at": None}


def _is(key: AssetKey) -> ColumnElement[bool]:
    return and_(LessonAsset.tenant_id == key.tenant_id, LessonAsset.video_id == key.video_id)


def _held_by(job: LessonAsset) -> ColumnElement[bool]:
    """The job still owns the row, for the version it started on."""
    return and_(
        _is(key_of(job)),
        LessonAsset.status == AssetStatus.PROCESSING,
        LessonAsset.lease_owner == job.lease_owner,
        LessonAsset.source_version == job.source_version,
    )


def key_of(asset: LessonAsset) -> AssetKey:
    return AssetKey(asset.tenant_id, asset.video_id)


async def get(session: AsyncSession, key: AssetKey) -> LessonAsset | None:
    result = await session.scalars(select(LessonAsset).where(_is(key)))
    return result.first()


async def lock(session: AsyncSession, key: AssetKey) -> LessonAsset | None:
    result = await session.scalars(select(LessonAsset).where(_is(key)).with_for_update())
    return result.first()


async def enqueue_version(session: AsyncSession, version: LessonVersion, *, revive: bool = False) -> bool:
    """Queue a lesson version for ingestion; one not newer than the stored version is a duplicate.

    A newer version drops the old transcript at once: captions for the old file must not play over
    the new one, even when the `video.removed` before it was lost. `revive` is for a caller that has
    just seen this very version READY in the catalogue (reconcile, read repair): a tombstone for it is
    then stale, left by a removal whose clock ran ahead, and the version is queued again.
    """
    row = insert(LessonAsset).values(
        tenant_id=version.key.tenant_id,
        video_id=version.key.video_id,
        course_id=version.course_id,
        source_version=version.source_version,
        hls_master_path=version.hls_master_path,
        duration_ms=version.duration_ms,
        status=AssetStatus.PENDING,
        queued_at=func.now(),
        attempts=0,
    )
    takes: ColumnElement[bool] = LessonAsset.source_version < row.excluded.source_version
    if revive:
        stale_tombstone = and_(
            LessonAsset.status == AssetStatus.REMOVED,
            LessonAsset.source_version == row.excluded.source_version,
        )
        takes = or_(takes, stale_tombstone)
    upsert = row.on_conflict_do_update(
        index_elements=[LessonAsset.tenant_id, LessonAsset.video_id],
        set_={
            "course_id": row.excluded.course_id,
            "source_version": row.excluded.source_version,
            "hls_master_path": row.excluded.hls_master_path,
            "duration_ms": row.excluded.duration_ms,
            **_FRESH,
        },
        where=takes,
    ).returning(LessonAsset.video_id)
    if (await session.execute(upsert)).first() is None:
        return False
    await delete_derived(session, version.key)
    return True


async def remove_if_not_newer(session: AsyncSession, key: AssetKey, bound: datetime) -> bool:
    """Tombstone the asset and drop what was derived from it, unless its version is newer than `bound`.

    `bound` is the removal's `occurredAt`, or the version reconcile saw: a removal that predates the
    version now stored (a replace whose new `video.ready` is already in) must not delete it.
    """
    stmt = (
        update(LessonAsset)
        .where(_is(key), LessonAsset.status != AssetStatus.REMOVED, LessonAsset.source_version <= bound)
        .values(**{**_FRESH, **_NO_LEASE, "status": AssetStatus.REMOVED, "queued_at": None})
        .returning(LessonAsset.video_id)
        .execution_options(synchronize_session=False)
    )
    if (await session.execute(stmt)).first() is None:
        return False
    await delete_derived(session, key)
    return True


async def requeue(session: AsyncSession, key: AssetKey) -> None:
    """Run ingestion again from scratch (admin Reprocess)."""
    stmt = update(LessonAsset).where(_is(key)).values(**_FRESH).execution_options(synchronize_session=False)
    await session.execute(stmt)
    await delete_derived(session, key)


async def delete_derived(session: AsyncSession, key: AssetKey) -> None:
    await session.execute(
        delete(TranscriptSegment).where(
            TranscriptSegment.tenant_id == key.tenant_id, TranscriptSegment.video_id == key.video_id
        )
    )
    await session.execute(
        delete(LessonChunk).where(
            LessonChunk.tenant_id == key.tenant_id, LessonChunk.video_id == key.video_id
        )
    )


async def claim_next(session: AsyncSession, owner: str, lease: timedelta) -> LessonAsset | None:
    """Claim the next due job: a PENDING row whose retry time has come, or a PROCESSING row whose
    worker's lease ran out. SKIP LOCKED lets any number of workers claim at once."""
    now = func.now()
    due = or_(
        and_(
            LessonAsset.status == AssetStatus.PENDING,
            or_(LessonAsset.next_attempt_at.is_(None), LessonAsset.next_attempt_at <= now),
        ),
        and_(LessonAsset.status == AssetStatus.PROCESSING, LessonAsset.lease_until < now),
    )
    pick = (
        select(LessonAsset.tenant_id, LessonAsset.video_id)
        .where(due)
        .order_by(func.coalesce(LessonAsset.next_attempt_at, LessonAsset.queued_at, LessonAsset.updated_at))
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    stmt = (
        update(LessonAsset)
        .where(tuple_(LessonAsset.tenant_id, LessonAsset.video_id).in_(pick))
        .values(
            status=AssetStatus.PROCESSING,
            lease_owner=owner,
            lease_until=now + lease,
            attempts=LessonAsset.attempts + 1,
            updated_at=now,
        )
        .returning(LessonAsset)
        .execution_options(synchronize_session=False)
    )
    return (await session.scalars(stmt)).first()


async def _update_held(session: AsyncSession, job: LessonAsset, values: dict[str, Any]) -> bool:
    stmt = (
        update(LessonAsset)
        .where(_held_by(job))
        .values(**values)
        .returning(LessonAsset.video_id)
        .execution_options(synchronize_session=False)
    )
    return (await session.execute(stmt)).first() is not None


async def renew_lease(session: AsyncSession, job: LessonAsset, lease: timedelta) -> bool:
    return await _update_held(session, job, {"lease_until": func.now() + lease})


async def lock_if_held(session: AsyncSession, job: LessonAsset) -> bool:
    """Lock the row for a stage's write, if the job still owns it for the same version."""
    result = await session.execute(select(LessonAsset.video_id).where(_held_by(job)).with_for_update())
    return result.first() is not None


async def stamp_transcript(session: AsyncSession, job: LessonAsset) -> bool:
    return await _update_held(session, job, {"transcript_at": func.now(), "updated_at": func.now()})


async def stamp_index(
    session: AsyncSession, job: LessonAsset, index_version: int, embedding_model: str
) -> bool:
    values = {
        "indexed_at": func.now(),
        "index_version": index_version,
        "embedding_model": embedding_model,
        "updated_at": func.now(),
    }
    return await _update_held(session, job, values)


async def finish(session: AsyncSession, job: LessonAsset, status: AssetStatus) -> bool:
    values = {
        **_NO_LEASE,
        "status": status,
        "error_code": None,
        "error_message": None,
        "updated_at": func.now(),
    }
    return await _update_held(session, job, values)


async def retry_later(session: AsyncSession, job: LessonAsset, delay: timedelta, message: str) -> bool:
    values = {
        **_NO_LEASE,
        "status": AssetStatus.PENDING,
        "next_attempt_at": func.now() + delay,
        "error_message": message,
        "updated_at": func.now(),
    }
    return await _update_held(session, job, values)


async def fail(session: AsyncSession, job: LessonAsset, code: str, message: str) -> bool:
    values = {
        **_NO_LEASE,
        "status": AssetStatus.FAILED,
        "error_code": code,
        "error_message": message,
        "updated_at": func.now(),
    }
    return await _update_held(session, job, values)


async def release(session: AsyncSession, job: LessonAsset) -> bool:
    """Hand an interrupted job back (worker shutdown) without counting the attempt."""
    values = {**_NO_LEASE, "status": AssetStatus.PENDING, "attempts": LessonAsset.attempts - 1}
    return await _update_held(session, job, values)


async def requeue_stale_index(
    session: AsyncSession, tenant_id: str, index_version: int, embedding_model: str
) -> int:
    """Queue READY lessons whose index was built by older code or another embedder; the transcript stays."""
    stmt = (
        update(LessonAsset)
        .where(
            LessonAsset.tenant_id == tenant_id,
            LessonAsset.status == AssetStatus.READY,
            LessonAsset.transcript_at.is_not(None),
            or_(
                LessonAsset.index_version.is_distinct_from(index_version),
                LessonAsset.embedding_model.is_distinct_from(embedding_model),
            ),
        )
        .values(
            status=AssetStatus.PENDING,
            queued_at=func.now(),
            attempts=0,
            next_attempt_at=None,
            indexed_at=None,
            updated_at=func.now(),
        )
        .returning(LessonAsset.video_id)
        .execution_options(synchronize_session=False)
    )
    return len((await session.execute(stmt)).all())


async def live_versions(session: AsyncSession, tenant_id: str) -> list[tuple[str, datetime]]:
    stmt = (
        select(LessonAsset.video_id, LessonAsset.source_version)
        .where(LessonAsset.tenant_id == tenant_id, LessonAsset.status != AssetStatus.REMOVED)
        .order_by(LessonAsset.video_id)
        .limit(LIVE_ASSETS_MAX)
    )
    return [(video_id, version) for video_id, version in await session.execute(stmt)]


async def status_counts(session: AsyncSession, tenant_id: str) -> dict[str, int]:
    stmt = (
        select(LessonAsset.status, func.count())
        .where(LessonAsset.tenant_id == tenant_id)
        .group_by(LessonAsset.status)
    )
    # .all() first: a Result has .keys(), so dict() would treat it as a mapping
    return dict((await session.execute(stmt)).all())


async def oldest_waiting(session: AsyncSession, tenant_id: str) -> datetime | None:
    stmt = select(func.min(LessonAsset.queued_at)).where(
        LessonAsset.tenant_id == tenant_id,
        LessonAsset.status.in_([AssetStatus.PENDING, AssetStatus.PROCESSING]),
    )
    return await session.scalar(stmt)


async def recent_failures(
    session: AsyncSession, tenant_id: str, limit: int = FAILED_LIST_MAX
) -> Sequence[LessonAsset]:
    stmt = (
        select(LessonAsset)
        .where(LessonAsset.tenant_id == tenant_id, LessonAsset.status == AssetStatus.FAILED)
        .order_by(LessonAsset.updated_at.desc())
        .limit(limit)
    )
    return (await session.scalars(stmt)).all()


async def for_course(session: AsyncSession, tenant_id: str, course_id: str) -> Sequence[LessonAsset]:
    stmt = (
        select(LessonAsset)
        .where(
            LessonAsset.tenant_id == tenant_id,
            LessonAsset.course_id == course_id,
            LessonAsset.status != AssetStatus.REMOVED,
        )
        .order_by(LessonAsset.created_at)
        .limit(COURSE_LESSONS_MAX)
    )
    return (await session.scalars(stmt)).all()
