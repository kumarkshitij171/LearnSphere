"""ingest/lifecycle.py without a database: durations, a lesson's version (D2), events that write nothing."""

import math
from datetime import UTC, datetime

import pytest
from sqlalchemy.exc import UnboundExecutionError
from sqlalchemy.ext.asyncio import async_sessionmaker

from ai_service.db.repos.assets import AssetKey, LessonVersion
from ai_service.ingest.events import LifecycleEvent, VideoReady, VideoRemoved
from ai_service.ingest.lifecycle import Outcome, apply_event, seconds_to_ms, version_of
from tests.unit.fakes import COURSE, READY_AT, make_lesson

# The most ai.lesson_assets.duration_ms, an int4 column, can hold.
INT4_MAX = 2_147_483_647


@pytest.mark.parametrize(
    ("seconds", "ms"),
    [
        (0, 0),
        (62, 62_000),
        (754.25, 754_250),
        (12.3456, 12_346),
        (0.0004, 0),
        (2_147_483.647, INT4_MAX),
    ],
)
def test_seconds_to_ms_rounds_to_whole_milliseconds(seconds: float, ms: int) -> None:
    assert seconds_to_ms(seconds) == ms


@pytest.mark.parametrize(
    "seconds", [None, -1, -0.001, math.nan, math.inf, -math.inf, 2_147_483.648, 1e300], ids=repr
)
def test_a_duration_the_column_cannot_hold_is_unknown(seconds: float | None) -> None:
    assert seconds_to_ms(seconds) is None


def test_a_ready_lesson_is_versioned_by_its_ready_at() -> None:
    assert version_of("learnsphere", make_lesson(video_id="vid-1", duration=754)) == LessonVersion(
        key=AssetKey("learnsphere", "vid-1"),
        course_id=COURSE.id,
        source_version=READY_AT,
        hls_master_path="vid-1/master.m3u8",
        duration_ms=754_000,
    )


@pytest.mark.parametrize("duration", [None, math.nan, math.inf, -5, 3e6], ids=repr)
def test_a_ready_lesson_without_a_usable_duration_is_versioned_without_one(duration: float | None) -> None:
    version = version_of("learnsphere", make_lesson(duration=duration))
    assert version is not None
    assert version.duration_ms is None


@pytest.mark.parametrize("status", ["UPLOADED", "TRANSCODING", "FAILED"])
def test_a_lesson_that_is_not_ready_has_no_version(status: str) -> None:
    assert version_of("learnsphere", make_lesson(status=status)) is None


def test_a_ready_lesson_without_ready_at_has_no_version() -> None:
    assert version_of("learnsphere", make_lesson(ready_at=None)) is None


def test_a_ready_lesson_outside_a_course_has_no_version() -> None:
    assert version_of("learnsphere", make_lesson(course=None)) is None


def ready(tenant_id: str | None = "learnsphere", course_id: str | None = "course-1") -> VideoReady:
    return VideoReady(
        event_type="video.ready",
        occurred_at=datetime(2026, 12, 2, 10, 0, 1, tzinfo=UTC),
        tenant_id=tenant_id,
        video_id="vid-1",
        course_id=course_id,
        ready_at=READY_AT,
        hls_master_path="vid-1/master.m3u8",
        duration=62,
    )


def removed(tenant_id: str | None = "learnsphere") -> VideoRemoved:
    return VideoRemoved(
        event_type="video.removed",
        occurred_at=datetime(2026, 12, 2, 11, tzinfo=UTC),
        tenant_id=tenant_id,
        video_id="vid-1",
        course_id="course-1",
        reason="DELETED",
    )


# A session factory with no engine: any statement raises, so IGNORED proves nothing was written.
NO_DATABASE = async_sessionmaker()


@pytest.mark.parametrize(
    "event", [ready("acme"), removed("acme"), ready("learnsphere-eu")], ids=["ready", "removed", "near-miss"]
)
async def test_an_event_for_a_tenant_this_service_does_not_serve_is_ignored(event: LifecycleEvent) -> None:
    assert await apply_event(NO_DATABASE, event, "learnsphere") is Outcome.IGNORED


async def test_a_ready_event_outside_a_course_writes_nothing() -> None:
    assert await apply_event(NO_DATABASE, ready(course_id=None), "learnsphere") is Outcome.IGNORED


@pytest.mark.parametrize(
    "event",
    [ready(), ready(tenant_id=None), removed(), removed(tenant_id=None)],
    ids=["ready", "ready-without-tenant", "removed", "removed-without-tenant"],
)
async def test_an_event_for_the_served_tenant_reaches_the_database(event: LifecycleEvent) -> None:
    with pytest.raises(UnboundExecutionError):
        await apply_event(NO_DATABASE, event, "learnsphere")
