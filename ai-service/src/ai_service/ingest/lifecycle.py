"""What a lesson's lifecycle means for its ingestion state: shared by the consumer, reconcile and the api."""

import math
from enum import StrEnum

from ai_service.catalogue.schemas import CatalogueLesson
from ai_service.db.engine import SessionFactory
from ai_service.db.repos import assets
from ai_service.db.repos.assets import AssetKey, LessonVersion
from ai_service.ingest.events import LifecycleEvent, VideoReady


class Outcome(StrEnum):
    QUEUED = "QUEUED"
    DUPLICATE = "DUPLICATE"
    REMOVED = "REMOVED"
    STALE = "STALE"
    IGNORED = "IGNORED"


# ai.lesson_assets.duration_ms is an integer column
MAX_DURATION_MS = 2**31 - 1


def seconds_to_ms(seconds: float | None) -> int | None:
    """A duration the column can hold, else unknown: the backend keeps an instructor's figure unchecked
    when ffprobe reports none, and JSON readers accept NaN and Infinity."""
    if seconds is None or not math.isfinite(seconds) or seconds < 0:
        return None
    ms = round(seconds * 1000)
    return ms if ms <= MAX_DURATION_MS else None


def version_of(tenant_id: str, lesson: CatalogueLesson) -> LessonVersion | None:
    """The version of a READY lesson the catalogue reports; None while it is not READY."""
    if not lesson.is_ready or lesson.ready_at is None or lesson.course_id is None:
        return None
    return LessonVersion(
        key=AssetKey(tenant_id, lesson.video_id),
        course_id=lesson.course_id,
        source_version=lesson.ready_at,
        hls_master_path=lesson.hls_master_path,
        duration_ms=seconds_to_ms(lesson.duration),
    )


async def apply_event(sessions: SessionFactory, event: LifecycleEvent, default_tenant: str) -> Outcome:
    # The catalogue serves one tenant, as the api does (§11.1): work filed under another could never
    # be served or reconciled, only paid for.
    if event.tenant_id not in (None, default_tenant):
        return Outcome.IGNORED
    key = AssetKey(default_tenant, event.video_id)
    if isinstance(event, VideoReady):
        if event.course_id is None:
            return Outcome.IGNORED
        version = LessonVersion(
            key=key,
            course_id=event.course_id,
            source_version=event.ready_at,
            hls_master_path=event.hls_master_path,
            duration_ms=seconds_to_ms(event.duration),
        )
        async with sessions.begin() as session:
            queued = await assets.enqueue_version(session, version)
        return Outcome.QUEUED if queued else Outcome.DUPLICATE

    async with sessions.begin() as session:
        removed = await assets.remove_if_not_newer(session, key, event.occurred_at)
    return Outcome.REMOVED if removed else Outcome.STALE
