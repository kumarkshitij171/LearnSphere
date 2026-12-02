"""Repairs what a lost Kafka event left behind (SYSTEM_DESIGN.md §7.1). Runs at startup, hourly, and on
an admin's request."""

from dataclasses import dataclass

from ai_service.catalogue.client import Catalogue
from ai_service.db.engine import SessionFactory
from ai_service.db.repos import assets
from ai_service.db.repos.assets import AssetKey
from ai_service.ingest.chunk import INDEX_VERSION
from ai_service.ingest.lifecycle import version_of


@dataclass(slots=True)
class ReconcileResult:
    scanned: int = 0
    queued: int = 0
    reindexed: int = 0
    removed: int = 0


async def reconcile(
    *,
    sessions: SessionFactory,
    catalogue: Catalogue,
    tenant_id: str,
    embedding_model: str,
    result: ReconcileResult | None = None,
) -> ReconcileResult:
    """Queue every READY lesson that is missing or newer than its asset, re-index those built by older
    code, and settle assets the catalogue no longer lists as READY.

    Absent from the READY list is not the same as deleted: a lesson being re-transcoded is absent too,
    so each one is looked up by id (404 → deleted; there but not READY → being replaced). Both drop
    the AI-derived rows. A failed walk stops before that step, so a partial list never removes anything.
    `result` is counted into as the sweep goes, so a caller still has the counts of a run that failed.
    """
    result = ReconcileResult() if result is None else result
    seen: set[str] = set()
    cursor: str | None = None
    while True:
        page = await catalogue.list_ready_lessons(cursor)
        result.scanned += len(page.lessons)
        seen.update(lesson.video_id for lesson in page.lessons)
        versions = [v for lesson in page.lessons if (v := version_of(tenant_id, lesson)) is not None]
        if versions:
            async with sessions.begin() as session:
                for version in versions:
                    if await assets.enqueue_version(session, version, revive=True):
                        result.queued += 1
        if not page.next_cursor:
            break
        cursor = page.next_cursor

    async with sessions.begin() as session:
        result.reindexed = await assets.requeue_stale_index(
            session, tenant_id, INDEX_VERSION, embedding_model
        )

    async with sessions() as session:
        live = await assets.live_versions(session, tenant_id)
    for video_id, stored in live:
        if video_id in seen:
            continue
        lesson = await catalogue.get_lesson(video_id)
        if lesson is not None and version_of(tenant_id, lesson) is not None:
            continue
        async with sessions.begin() as session:
            if await assets.remove_if_not_newer(session, AssetKey(tenant_id, video_id), stored):
                result.removed += 1
    return result
