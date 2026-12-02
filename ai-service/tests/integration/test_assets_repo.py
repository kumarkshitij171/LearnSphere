"""The job queue in ai.lesson_assets (SYSTEM_DESIGN.md §7.1): versions, claims, leases and the admin reads."""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta

import pytest
from sqlalchemy import func
from sqlalchemy.ext.asyncio import AsyncSession

from ai_service.db.engine import SessionFactory
from ai_service.db.models import AssetErrorCode, AssetStatus, LessonAsset
from ai_service.db.repos import assets
from ai_service.db.repos.assets import LessonVersion
from ai_service.ingest.chunk import INDEX_VERSION
from tests.integration.support import (
    COURSE_ID,
    DURATION_MS,
    EMBED_MODEL,
    LEASE,
    LESSON,
    TENANT,
    V1,
    V2,
    claim,
    derived_counts,
    enqueue,
    fetch,
    key,
    ready,
    scalar,
    set_columns,
    tombstone,
    version,
)

pytestmark = pytest.mark.integration

HeldWrite = Callable[[AsyncSession, LessonAsset], Awaitable[bool]]

# Every write a job makes; each must land only while the job still holds the row for its version.
HELD_WRITES: dict[str, HeldWrite] = {
    "lock_if_held": assets.lock_if_held,
    "stamp_transcript": assets.stamp_transcript,
    "stamp_index": lambda s, job: assets.stamp_index(s, job, INDEX_VERSION, EMBED_MODEL),
    "finish": lambda s, job: assets.finish(s, job, AssetStatus.READY),
    "fail": lambda s, job: assets.fail(s, job, AssetErrorCode.CORRUPT_MEDIA, "unreadable"),
    "retry_later": lambda s, job: assets.retry_later(s, job, timedelta(minutes=1), "later"),
    "release": assets.release,
    "renew_lease": lambda s, job: assets.renew_lease(s, job, LEASE),
}
held_writes = pytest.mark.parametrize("write", list(HELD_WRITES.values()), ids=list(HELD_WRITES))


def state_of(row: LessonAsset) -> tuple[object, ...]:
    return (
        row.status,
        row.source_version,
        row.attempts,
        row.lease_owner,
        row.lease_until,
        row.next_attempt_at,
        row.transcript_at,
        row.indexed_at,
        row.index_version,
        row.embedding_model,
        row.error_code,
        row.error_message,
        row.updated_at,
    )


async def held_job(sessions: SessionFactory) -> LessonAsset:
    await enqueue(sessions, version())
    job = await claim(sessions)
    assert job is not None
    return job


async def apply(sessions: SessionFactory, write: HeldWrite, job: LessonAsset) -> bool:
    async with sessions.begin() as session:
        return await write(session, job)


async def test_enqueue_creates_a_pending_asset(sessions: SessionFactory) -> None:
    assert await enqueue(sessions, version()) is True

    row = await fetch(sessions)
    assert (row.status, row.course_id, row.source_version, row.attempts) == (
        AssetStatus.PENDING,
        COURSE_ID,
        V1,
        0,
    )
    assert (row.hls_master_path, row.duration_ms) == (f"{LESSON}/master.m3u8", DURATION_MS)
    assert row.queued_at is not None


@pytest.mark.parametrize("at", [V1, V1 - timedelta(minutes=1)], ids=["same", "older"])
async def test_enqueue_of_a_version_not_newer_is_a_duplicate(sessions: SessionFactory, at: datetime) -> None:
    lesson = await ready(sessions)
    before = state_of(await fetch(sessions))

    assert await enqueue(sessions, version(at=at)) is False

    assert state_of(await fetch(sessions)) == before
    assert await derived_counts(sessions, lesson.key) == (3, 1)


@pytest.mark.parametrize(
    "status", [AssetStatus.READY, AssetStatus.PROCESSING, AssetStatus.FAILED, AssetStatus.REMOVED]
)
async def test_enqueue_of_a_newer_version_starts_over(sessions: SessionFactory, status: AssetStatus) -> None:
    lesson = await ready(sessions)
    await set_columns(
        sessions,
        status=status,
        attempts=2,
        lease_owner="worker-2",
        lease_until=func.now(),
        next_attempt_at=func.now(),
        error_code=AssetErrorCode.GAVE_UP,
        error_message="RuntimeError: boom",
    )
    newer = LessonVersion(lesson.key, "course-2", V2, f"{LESSON}/v2/master.m3u8", 90_000)

    assert await enqueue(sessions, newer) is True

    row = await fetch(sessions)
    assert (row.status, row.course_id, row.source_version, row.hls_master_path, row.duration_ms) == (
        AssetStatus.PENDING,
        "course-2",
        V2,
        f"{LESSON}/v2/master.m3u8",
        90_000,
    )
    assert (row.attempts, row.lease_owner, row.lease_until, row.next_attempt_at) == (0, None, None, None)
    assert (row.error_code, row.error_message) == (None, None)
    assert (row.transcript_at, row.indexed_at, row.index_version, row.embedding_model) == (
        None,
        None,
        None,
        None,
    )
    assert await derived_counts(sessions, lesson.key) == (0, 0)


async def test_revive_queues_a_tombstone_of_the_same_version_again(sessions: SessionFactory) -> None:
    await tombstone(sessions)

    assert await enqueue(sessions, version(), revive=True) is True

    row = await fetch(sessions)
    assert (row.status, row.source_version, row.attempts, row.error_code) == (
        AssetStatus.PENDING,
        V1,
        0,
        None,
    )
    assert row.queued_at is not None
    job = await claim(sessions)
    assert job is not None
    assert job.video_id == LESSON


@pytest.mark.parametrize(
    ("stored", "status", "revive"),
    [
        (V1, AssetStatus.REMOVED, False),
        (V2, AssetStatus.REMOVED, True),
        (V1, AssetStatus.READY, True),
        (V1, AssetStatus.READY, False),
        (V1, AssetStatus.PROCESSING, True),
        (V1, AssetStatus.FAILED, True),
    ],
    ids=[
        "tombstone-without-revive",
        "newer-tombstone",
        "ready",
        "ready-without-revive",
        "processing",
        "failed",
    ],
)
async def test_enqueue_of_the_same_version_revives_nothing_else(
    sessions: SessionFactory, stored: datetime, status: AssetStatus, revive: bool
) -> None:
    if status == AssetStatus.REMOVED:
        await tombstone(sessions, at=stored)
    else:
        await ready(sessions, at=stored)
        await set_columns(sessions, status=status)
    before = state_of(await fetch(sessions))
    derived = await derived_counts(sessions, key())

    assert await enqueue(sessions, version(), revive=revive) is False

    assert state_of(await fetch(sessions)) == before
    assert await derived_counts(sessions, key()) == derived


@pytest.mark.parametrize("bound", [V1, V2], ids=["at-the-version", "after-it"])
async def test_remove_tombstones_the_asset_and_drops_what_was_derived(
    sessions: SessionFactory, bound: datetime
) -> None:
    lesson = await ready(sessions)

    async with sessions.begin() as session:
        assert await assets.remove_if_not_newer(session, lesson.key, bound) is True

    row = await fetch(sessions)
    assert (row.status, row.source_version, row.queued_at, row.attempts, row.lease_owner) == (
        AssetStatus.REMOVED,
        V1,
        None,
        0,
        None,
    )
    assert (row.transcript_at, row.indexed_at, row.index_version) == (None, None, None)
    assert await derived_counts(sessions, lesson.key) == (0, 0)


async def test_remove_keeps_a_version_newer_than_its_bound(sessions: SessionFactory) -> None:
    lesson = await ready(sessions)
    before = state_of(await fetch(sessions))

    async with sessions.begin() as session:
        assert await assets.remove_if_not_newer(session, lesson.key, V1 - timedelta(seconds=1)) is False

    assert state_of(await fetch(sessions)) == before
    assert await derived_counts(sessions, lesson.key) == (3, 1)


async def test_remove_of_a_removed_or_unknown_asset_changes_nothing(sessions: SessionFactory) -> None:
    lesson = await ready(sessions)
    async with sessions.begin() as session:
        assert await assets.remove_if_not_newer(session, lesson.key, V2) is True
    removed = state_of(await fetch(sessions))

    async with sessions.begin() as session:
        assert await assets.remove_if_not_newer(session, lesson.key, V2) is False
        assert await assets.remove_if_not_newer(session, key("lesson-unknown"), V2) is False

    assert state_of(await fetch(sessions)) == removed


async def test_claim_takes_a_due_job_under_a_lease(sessions: SessionFactory) -> None:
    await enqueue(sessions, version())

    job = await claim(sessions, "worker-1", timedelta(minutes=30))

    assert job is not None
    assert (job.video_id, job.status, job.lease_owner, job.attempts) == (
        LESSON,
        AssetStatus.PROCESSING,
        "worker-1",
        1,
    )
    assert job.lease_until is not None
    assert job.lease_until - job.updated_at == timedelta(minutes=30)
    assert state_of(await fetch(sessions)) == state_of(job)


async def test_claim_waits_for_a_retry_to_fall_due(sessions: SessionFactory) -> None:
    await enqueue(sessions, version())
    await set_columns(sessions, next_attempt_at=func.now() + timedelta(hours=1))

    assert await claim(sessions) is None

    await set_columns(sessions, next_attempt_at=func.now() - timedelta(seconds=1))
    job = await claim(sessions)
    assert job is not None
    assert job.video_id == LESSON


async def test_claim_takes_the_longest_waiting_job_first(sessions: SessionFactory) -> None:
    for video_id, minutes in [("lesson-new", 30), ("lesson-old", 10), ("lesson-mid", 20)]:
        await enqueue(sessions, version(video_id))
        await set_columns(sessions, video_id, queued_at=V1 + timedelta(minutes=minutes))

    claimed = [await claim(sessions) for _ in range(3)]

    assert [job.video_id if job else None for job in claimed] == ["lesson-old", "lesson-mid", "lesson-new"]


async def test_claim_leaves_a_live_lease_and_reclaims_an_expired_one(sessions: SessionFactory) -> None:
    await enqueue(sessions, version())
    assert await claim(sessions, "worker-1") is not None
    assert await claim(sessions, "worker-2") is None

    await set_columns(sessions, lease_until=func.now() - timedelta(seconds=1))
    job = await claim(sessions, "worker-2")

    assert job is not None
    assert (job.lease_owner, job.attempts) == ("worker-2", 2)


@pytest.mark.parametrize(
    "status", [AssetStatus.READY, AssetStatus.NO_AUDIO, AssetStatus.FAILED, AssetStatus.REMOVED]
)
async def test_claim_ignores_a_settled_asset(sessions: SessionFactory, status: AssetStatus) -> None:
    await enqueue(sessions, version())
    await set_columns(sessions, status=status)

    assert await claim(sessions) is None


async def test_concurrent_claims_take_different_jobs(sessions: SessionFactory) -> None:
    for video_id in ("lesson-a", "lesson-b"):
        await enqueue(sessions, version(video_id))

    async with sessions.begin() as first:
        one = await assets.claim_next(first, "worker-1", LEASE)
        # The first claim holds its row lock until it commits; SKIP LOCKED passes over that row.
        async with sessions.begin() as second:
            two = await asyncio.wait_for(assets.claim_next(second, "worker-2", LEASE), timeout=10)

    assert one is not None
    assert two is not None
    assert {one.video_id, two.video_id} == {"lesson-a", "lesson-b"}


async def test_a_claim_takes_exactly_one_job(sessions: SessionFactory) -> None:
    for video_id in ("lesson-a", "lesson-b", "lesson-c"):
        await enqueue(sessions, version(video_id))

    assert await claim(sessions) is not None

    assert await scalar(sessions, "SELECT count(*) FROM ai.lesson_assets WHERE status = 'PROCESSING'") == 1


@held_writes
async def test_a_job_writes_while_it_holds_the_row(sessions: SessionFactory, write: HeldWrite) -> None:
    job = await held_job(sessions)

    assert await apply(sessions, write, job) is True


@held_writes
async def test_a_job_cannot_write_once_another_worker_holds_the_row(
    sessions: SessionFactory, write: HeldWrite
) -> None:
    job = await held_job(sessions)
    await set_columns(sessions, lease_owner="worker-2")
    before = state_of(await fetch(sessions))

    assert await apply(sessions, write, job) is False

    assert state_of(await fetch(sessions)) == before


@held_writes
async def test_a_job_cannot_write_once_a_newer_version_is_claimed(
    sessions: SessionFactory, write: HeldWrite
) -> None:
    job = await held_job(sessions)
    assert await enqueue(sessions, version(at=V2)) is True
    # The same owner claims it again: only the version tells the two jobs apart.
    assert await claim(sessions) is not None
    before = state_of(await fetch(sessions))

    assert await apply(sessions, write, job) is False

    assert state_of(await fetch(sessions)) == before


async def test_stamps_record_each_finished_stage(sessions: SessionFactory) -> None:
    job = await held_job(sessions)

    async with sessions.begin() as session:
        assert await assets.stamp_transcript(session, job) is True
        assert await assets.stamp_index(session, job, INDEX_VERSION, EMBED_MODEL) is True

    row = await fetch(sessions)
    assert row.status == AssetStatus.PROCESSING
    assert row.transcript_at is not None
    assert row.indexed_at is not None
    assert (row.index_version, row.embedding_model) == (INDEX_VERSION, EMBED_MODEL)


async def test_finish_settles_the_job_and_frees_the_row(sessions: SessionFactory) -> None:
    job = await held_job(sessions)
    await set_columns(sessions, error_message="TimeoutError: an earlier attempt")

    async with sessions.begin() as session:
        assert await assets.finish(session, job, AssetStatus.READY) is True

    row = await fetch(sessions)
    assert (row.status, row.lease_owner, row.lease_until, row.next_attempt_at) == (
        AssetStatus.READY,
        None,
        None,
        None,
    )
    assert (row.error_code, row.error_message) == (None, None)


async def test_fail_records_the_error_and_frees_the_row(sessions: SessionFactory) -> None:
    job = await held_job(sessions)

    async with sessions.begin() as session:
        assert (
            await assets.fail(session, job, AssetErrorCode.SOURCE_MISSING, "the playlist is missing") is True
        )

    row = await fetch(sessions)
    assert (row.status, row.error_code, row.error_message) == (
        AssetStatus.FAILED,
        AssetErrorCode.SOURCE_MISSING,
        "the playlist is missing",
    )
    assert (row.lease_owner, row.lease_until, row.attempts) == (None, None, 1)


async def test_retry_later_schedules_the_next_attempt(sessions: SessionFactory) -> None:
    job = await held_job(sessions)

    async with sessions.begin() as session:
        assert await assets.retry_later(session, job, timedelta(minutes=5), "TimeoutError: S3") is True

    row = await fetch(sessions)
    assert (row.status, row.error_message, row.lease_owner, row.lease_until, row.attempts) == (
        AssetStatus.PENDING,
        "TimeoutError: S3",
        None,
        None,
        1,
    )
    assert row.next_attempt_at is not None
    assert row.next_attempt_at - row.updated_at == timedelta(minutes=5)
    assert await claim(sessions) is None


async def test_release_hands_the_job_back_without_counting_the_attempt(sessions: SessionFactory) -> None:
    job = await held_job(sessions)

    async with sessions.begin() as session:
        assert await assets.release(session, job) is True

    row = await fetch(sessions)
    assert (row.status, row.attempts, row.lease_owner, row.lease_until, row.next_attempt_at) == (
        AssetStatus.PENDING,
        0,
        None,
        None,
        None,
    )
    assert await claim(sessions) is not None


async def test_renew_lease_moves_the_lease_on(sessions: SessionFactory) -> None:
    job = await held_job(sessions)
    first = (await fetch(sessions)).lease_until

    async with sessions.begin() as session:
        assert await assets.renew_lease(session, job, timedelta(hours=2)) is True

    renewed = (await fetch(sessions)).lease_until
    assert first is not None
    assert renewed is not None
    assert renewed - first > timedelta(hours=1)


async def test_requeue_starts_ingestion_over(sessions: SessionFactory) -> None:
    lesson = await ready(sessions)
    await set_columns(
        sessions,
        status=AssetStatus.FAILED,
        attempts=4,
        error_code=AssetErrorCode.GAVE_UP,
        error_message="RuntimeError: boom",
    )

    async with sessions.begin() as session:
        await assets.requeue(session, lesson.key)

    row = await fetch(sessions)
    assert (row.status, row.source_version, row.attempts, row.error_code, row.error_message) == (
        AssetStatus.PENDING,
        V1,
        0,
        None,
        None,
    )
    assert (row.transcript_at, row.indexed_at, row.index_version, row.embedding_model) == (
        None,
        None,
        None,
        None,
    )
    assert await derived_counts(sessions, lesson.key) == (0, 0)
    assert await claim(sessions) is not None


async def test_requeue_stale_index_queues_ready_lessons_indexed_by_other_code(
    sessions: SessionFactory,
) -> None:
    await ready(sessions, "lesson-current")
    stale = [
        await ready(sessions, "lesson-old-code", index_version=INDEX_VERSION - 1),
        await ready(sessions, "lesson-old-model", embedding_model="old-embedder"),
        await ready(sessions, "lesson-never-indexed", index_version=None, embedding_model=None),
    ]
    await ready(sessions, "lesson-failed", index_version=INDEX_VERSION - 1)
    await set_columns(sessions, "lesson-failed", status=AssetStatus.FAILED)
    await ready(sessions, "lesson-elsewhere", tenant="acme", index_version=INDEX_VERSION - 1)

    async with sessions.begin() as session:
        queued = await assets.requeue_stale_index(session, TENANT, INDEX_VERSION, EMBED_MODEL)

    assert queued == len(stale)
    for lesson in stale:
        row = await fetch(sessions, lesson.key.video_id)
        assert (row.status, row.attempts, row.indexed_at) == (AssetStatus.PENDING, 0, None)
        assert row.transcript_at is not None
        assert await derived_counts(sessions, lesson.key) == (3, 1)
    assert (await fetch(sessions, "lesson-current")).status == AssetStatus.READY
    assert (await fetch(sessions, "lesson-failed")).status == AssetStatus.FAILED
    assert (await fetch(sessions, "lesson-elsewhere", "acme")).status == AssetStatus.READY


async def test_live_versions_lists_a_tenant_s_assets_except_removed_ones(sessions: SessionFactory) -> None:
    await enqueue(sessions, version("lesson-b", V2))
    await enqueue(sessions, version("lesson-a"))
    await enqueue(sessions, version("lesson-removed"))
    await set_columns(sessions, "lesson-removed", status=AssetStatus.REMOVED)
    await enqueue(sessions, version("lesson-elsewhere", tenant="acme"))

    async with sessions() as session:
        assert await assets.live_versions(session, TENANT) == [("lesson-a", V1), ("lesson-b", V2)]


async def test_status_counts_count_a_tenant_s_assets_by_status(sessions: SessionFactory) -> None:
    for video_id, status in [
        ("lesson-a", AssetStatus.PENDING),
        ("lesson-b", AssetStatus.PENDING),
        ("lesson-c", AssetStatus.READY),
        ("lesson-d", AssetStatus.FAILED),
    ]:
        await enqueue(sessions, version(video_id))
        await set_columns(sessions, video_id, status=status)
    await enqueue(sessions, version("lesson-elsewhere", tenant="acme"))

    async with sessions() as session:
        assert await assets.status_counts(session, TENANT) == {"PENDING": 2, "READY": 1, "FAILED": 1}


async def test_oldest_waiting_is_the_earliest_queued_lesson_not_yet_done(sessions: SessionFactory) -> None:
    async with sessions() as session:
        assert await assets.oldest_waiting(session, TENANT) is None
    for video_id, status, minutes in [
        ("lesson-done", AssetStatus.READY, 0),
        ("lesson-waiting", AssetStatus.PENDING, 20),
        ("lesson-running", AssetStatus.PROCESSING, 10),
        ("lesson-later", AssetStatus.PENDING, 30),
    ]:
        await enqueue(sessions, version(video_id))
        await set_columns(sessions, video_id, status=status, queued_at=V1 + timedelta(minutes=minutes))
    await enqueue(sessions, version("lesson-elsewhere", tenant="acme"))
    await set_columns(sessions, "lesson-elsewhere", "acme", queued_at=V1 - timedelta(days=1))

    async with sessions() as session:
        assert await assets.oldest_waiting(session, TENANT) == V1 + timedelta(minutes=10)


async def test_recent_failures_are_newest_first_and_capped(sessions: SessionFactory) -> None:
    for video_id, minutes in [("lesson-first", 0), ("lesson-third", 20), ("lesson-second", 10)]:
        await enqueue(sessions, version(video_id))
        await set_columns(
            sessions, video_id, status=AssetStatus.FAILED, updated_at=V1 + timedelta(minutes=minutes)
        )
    await enqueue(sessions, version("lesson-pending"))

    async with sessions() as session:
        failed = await assets.recent_failures(session, TENANT, limit=2)

    assert [row.video_id for row in failed] == ["lesson-third", "lesson-second"]


async def test_for_course_lists_a_course_s_live_assets_oldest_first(sessions: SessionFactory) -> None:
    for video_id, minutes in [("lesson-second", 10), ("lesson-first", 0)]:
        await enqueue(sessions, version(video_id))
        await set_columns(sessions, video_id, created_at=V1 + timedelta(minutes=minutes))
    await enqueue(sessions, version("lesson-removed"))
    await set_columns(sessions, "lesson-removed", status=AssetStatus.REMOVED)
    await enqueue(sessions, version("lesson-other-course", course_id="course-2"))
    await enqueue(sessions, version("lesson-elsewhere", tenant="acme"))

    async with sessions() as session:
        rows = await assets.for_course(session, TENANT, COURSE_ID)

    assert [row.video_id for row in rows] == ["lesson-first", "lesson-second"]
