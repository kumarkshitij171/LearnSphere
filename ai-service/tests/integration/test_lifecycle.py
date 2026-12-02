"""What a `video.lifecycle` event does to a lesson's ingestion state (SYSTEM_DESIGN.md §6.1, §7.1)."""

import json
import math
from datetime import datetime, timedelta

import pytest
from sqlalchemy import select

from ai_service.db.engine import SessionFactory
from ai_service.db.models import AssetStatus, LessonAsset
from ai_service.db.repos import assets
from ai_service.ingest.events import LifecycleEvent, VideoReady, VideoRemoved, parse_event
from ai_service.ingest.lifecycle import Outcome, apply_event
from tests.integration.support import (
    COURSE_ID,
    LESSON,
    TENANT,
    V1,
    V2,
    derived_counts,
    fetch,
    key,
    ready,
    tombstone,
)

pytestmark = pytest.mark.integration


def ready_event(
    *,
    ready_at: datetime = V1,
    course_id: str | None = COURSE_ID,
    tenant_id: str | None = None,
    duration: float | None = 61.5,
) -> VideoReady:
    return VideoReady(
        event_type="video.ready",
        occurred_at=ready_at,
        tenant_id=tenant_id,
        video_id=LESSON,
        course_id=course_id,
        ready_at=ready_at,
        hls_master_path=f"{LESSON}/master.m3u8",
        duration=duration,
    )


def removed_event(occurred_at: datetime, *, reason: str = "DELETED", video_id: str = LESSON) -> VideoRemoved:
    return VideoRemoved(
        event_type="video.removed",
        occurred_at=occurred_at,
        video_id=video_id,
        course_id=COURSE_ID,
        reason=reason,
    )


async def apply(sessions: SessionFactory, event: LifecycleEvent) -> Outcome:
    return await apply_event(sessions, event, TENANT)


async def test_a_ready_record_as_the_backend_publishes_it_queues_the_lesson(sessions: SessionFactory) -> None:
    record = {
        "eventId": "5f0c6d1e-2f7a-4f43-9a52-2d3c9f1b7e10",
        "eventType": "video.ready",
        "occurredAt": "2026-11-24T10:00:00Z",
        "tenantId": TENANT,
        "videoId": LESSON,
        "courseId": COURSE_ID,
        "readyAt": "2026-11-24T10:00:00Z",
        "hlsMasterPath": f"{LESSON}/master.m3u8",
        "duration": 754,
    }
    event = parse_event(json.dumps(record).encode())
    assert event is not None

    assert await apply(sessions, event) == Outcome.QUEUED

    row = await fetch(sessions)
    assert (row.status, row.course_id, row.source_version, row.hls_master_path, row.duration_ms) == (
        AssetStatus.PENDING,
        COURSE_ID,
        V1,
        f"{LESSON}/master.m3u8",
        754_000,
    )


@pytest.mark.parametrize(
    "duration",
    [3_000_000.0, math.nan, math.inf, -math.inf, -1.0],
    ids=["past-int4", "nan", "infinity", "minus-infinity", "negative"],
)
async def test_a_duration_the_column_cannot_hold_is_queued_as_unknown(
    sessions: SessionFactory, duration: float
) -> None:
    assert await apply(sessions, ready_event(duration=duration)) == Outcome.QUEUED

    row = await fetch(sessions)
    assert (row.status, row.duration_ms) == (AssetStatus.PENDING, None)


async def test_the_longest_duration_the_column_holds_is_kept(sessions: SessionFactory) -> None:
    assert await apply(sessions, ready_event(duration=2_147_483.647)) == Outcome.QUEUED

    assert (await fetch(sessions)).duration_ms == 2**31 - 1


async def test_a_ready_event_without_a_course_is_ignored(sessions: SessionFactory) -> None:
    assert await apply(sessions, ready_event(course_id=None)) == Outcome.IGNORED

    async with sessions() as session:
        assert await assets.get(session, key()) is None


@pytest.mark.parametrize("ready_at", [V1, V1 - timedelta(hours=1)], ids=["same", "older"])
async def test_a_ready_event_not_newer_than_the_stored_version_is_a_duplicate(
    sessions: SessionFactory, ready_at: datetime
) -> None:
    lesson = await ready(sessions)

    assert await apply(sessions, ready_event(ready_at=ready_at)) == Outcome.DUPLICATE

    row = await fetch(sessions)
    assert (row.status, row.source_version) == (AssetStatus.READY, V1)
    assert await derived_counts(sessions, lesson.key) == (3, 1)


async def test_a_ready_event_for_a_removed_version_does_not_bring_it_back(sessions: SessionFactory) -> None:
    # A redelivered event is no proof the lesson is still READY; only the catalogue's word revives it.
    lesson = await tombstone(sessions)

    assert await apply(sessions, ready_event()) == Outcome.DUPLICATE

    row = await fetch(sessions)
    assert (row.status, row.source_version) == (AssetStatus.REMOVED, V1)
    assert await derived_counts(sessions, lesson.key) == (0, 0)


async def test_a_newer_ready_event_queues_the_new_version_without_the_old_transcript(
    sessions: SessionFactory,
) -> None:
    lesson = await ready(sessions)

    assert await apply(sessions, ready_event(ready_at=V2)) == Outcome.QUEUED

    row = await fetch(sessions)
    assert (row.status, row.source_version, row.duration_ms, row.transcript_at) == (
        AssetStatus.PENDING,
        V2,
        61_500,
        None,
    )
    assert await derived_counts(sessions, lesson.key) == (0, 0)


@pytest.mark.parametrize("reason", ["DELETED", "REPLACED", "RETRANSCODE"])
async def test_a_removal_after_the_stored_version_removes_the_lesson(
    sessions: SessionFactory, reason: str
) -> None:
    lesson = await ready(sessions)

    assert await apply(sessions, removed_event(V1 + timedelta(minutes=5), reason=reason)) == Outcome.REMOVED

    assert (await fetch(sessions)).status == AssetStatus.REMOVED
    assert await derived_counts(sessions, lesson.key) == (0, 0)


async def test_a_removal_older_than_the_stored_version_is_stale(sessions: SessionFactory) -> None:
    # A replace whose new file's video.ready arrived before the old file's video.removed.
    lesson = await ready(sessions, at=V2)

    assert await apply(sessions, removed_event(V1, reason="REPLACED")) == Outcome.STALE

    row = await fetch(sessions)
    assert (row.status, row.source_version) == (AssetStatus.READY, V2)
    assert await derived_counts(sessions, lesson.key) == (3, 1)


async def test_a_removal_of_an_unknown_or_removed_lesson_is_stale(sessions: SessionFactory) -> None:
    assert await apply(sessions, removed_event(V2, video_id="lesson-unknown")) == Outcome.STALE

    await ready(sessions)
    assert await apply(sessions, removed_event(V2)) == Outcome.REMOVED
    assert await apply(sessions, removed_event(V2)) == Outcome.STALE


@pytest.mark.parametrize("tenant_id", [None, TENANT], ids=["missing", "default"])
async def test_an_event_without_a_tenant_or_for_the_served_one_is_queued_there(
    sessions: SessionFactory, tenant_id: str | None
) -> None:
    assert await apply(sessions, ready_event(tenant_id=tenant_id)) == Outcome.QUEUED

    assert (await fetch(sessions, LESSON, TENANT)).status == AssetStatus.PENDING


async def test_an_event_for_another_tenant_is_ignored_and_files_nothing(sessions: SessionFactory) -> None:
    assert await apply(sessions, ready_event(tenant_id="acme")) == Outcome.IGNORED

    async with sessions() as session:
        assert (await session.scalars(select(LessonAsset))).all() == []
