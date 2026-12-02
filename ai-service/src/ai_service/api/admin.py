import asyncio
import logging
from dataclasses import asdict
from typing import Any

from fastapi import APIRouter
from sqlalchemy.exc import SQLAlchemyError

from ai_service.api.deps import State, VideoId
from ai_service.api.schemas import (
    FailedLessonOut,
    LessonsOverviewOut,
    OverviewCountsOut,
    OverviewOut,
    ReconcileOut,
    ReprocessOut,
)
from ai_service.auth.context import AuthedContext
from ai_service.auth.deps import AdminContext
from ai_service.catalogue.client import Catalogue, CatalogueUnavailable
from ai_service.db.models import AssetStatus
from ai_service.db.repos import assets, audit
from ai_service.db.repos.assets import AssetKey
from ai_service.db.repos.audit import AuditAction
from ai_service.errors import AppError, ErrorCode
from ai_service.ingest.reconcile import ReconcileResult, reconcile
from ai_service.state import AppState

log = logging.getLogger(__name__)

router = APIRouter(prefix="/admin", tags=["admin"])

TITLE_LOOKUPS_AT_ONCE = 10
ASSET_ENTITY = "lesson_asset"


@router.get("/overview", response_model=OverviewOut)
async def overview(context: AdminContext, state: State) -> OverviewOut:
    """Is ingestion going well? Phase 1 has the lessons group only (SYSTEM_DESIGN.md §29)."""
    async with state.sessions() as session:
        counts = await assets.status_counts(session, context.tenant_id)
        oldest = await assets.oldest_waiting(session, context.tenant_id)
        failed = await assets.recent_failures(session, context.tenant_id)
    titles = await _titles(state.catalogue, [row.video_id for row in failed])
    return OverviewOut(
        lessons=LessonsOverviewOut(
            counts=OverviewCountsOut(
                pending=counts.get(AssetStatus.PENDING, 0),
                processing=counts.get(AssetStatus.PROCESSING, 0),
                ready=counts.get(AssetStatus.READY, 0),
                no_audio=counts.get(AssetStatus.NO_AUDIO, 0),
                failed=counts.get(AssetStatus.FAILED, 0),
            ),
            oldest_waiting_since=oldest,
            failed_lessons=[
                FailedLessonOut(
                    video_id=row.video_id,
                    course_id=row.course_id,
                    title=titles.get(row.video_id),
                    error_code=row.error_code,
                    error_message=row.error_message,
                    attempts=row.attempts,
                    updated_at=row.updated_at,
                )
                for row in failed
            ],
        )
    )


@router.post("/lessons/{video_id}/reprocess", response_model=ReprocessOut)
async def reprocess(video_id: VideoId, context: AdminContext, state: State) -> ReprocessOut:
    """Run ingestion again from scratch; the change and its audit row commit together."""
    key = AssetKey(context.tenant_id, video_id)
    async with state.sessions.begin() as session:
        row = await assets.lock(session, key)
        if row is None:
            raise AppError(ErrorCode.NOT_FOUND, "The AI service has not picked this lesson up yet.")
        if row.status == AssetStatus.REMOVED:
            raise AppError(ErrorCode.LESSON_NOT_READY, "This lesson is no longer READY in the catalogue.")
        before = {"status": row.status, "errorCode": row.error_code, "attempts": row.attempts}
        await assets.requeue(session, key)
        await audit.record(
            session,
            tenant_id=context.tenant_id,
            actor=context.user,
            action=AuditAction.LESSON_REPROCESS,
            entity_type=ASSET_ENTITY,
            entity_id=video_id,
            before=before,
            after={"status": AssetStatus.PENDING, "errorCode": None, "attempts": 0},
        )
    log.info("Admin %s queued %s for reprocessing", context.user.id, video_id)
    return ReprocessOut(video_id=video_id, status="PENDING")


@router.post("/reconcile", response_model=ReconcileOut)
async def run_reconcile(context: AdminContext, state: State) -> ReconcileOut:
    """Run the reconcile sweep now. It is many small idempotent writes, so its audit row records who ran
    it and what it changed, once it has finished."""
    result = ReconcileResult()
    try:
        await reconcile(
            sessions=state.sessions,
            catalogue=state.catalogue,
            tenant_id=context.tenant_id,
            embedding_model=state.settings.ai_embed_model,
            result=result,
        )
    except CatalogueUnavailable:
        # what the run changed before the catalogue failed is still audited
        await _audit_reconcile(state, context, {**asdict(result), "error": ErrorCode.CATALOGUE_UNAVAILABLE})
        raise
    counts = asdict(result)
    await _audit_reconcile(state, context, counts)
    log.info("Admin %s ran reconcile: %s", context.user.id, counts)
    return ReconcileOut(**counts)


async def _audit_reconcile(state: AppState, context: AuthedContext, after: dict[str, Any]) -> None:
    try:
        async with state.sessions.begin() as session:
            await audit.record(
                session,
                tenant_id=context.tenant_id,
                actor=context.user,
                action=AuditAction.RECONCILE,
                entity_type="tenant",
                entity_id=context.tenant_id,
                before=None,
                after=after,
            )
    except (SQLAlchemyError, OSError):
        log.exception("Could not write the audit row for a reconcile run by %s", context.user.id)
        raise


async def _titles(catalogue: Catalogue, video_ids: list[str]) -> dict[str, str]:
    """Lesson titles for the failed list, best effort: a lesson the catalogue cannot name keeps its id."""
    gate = asyncio.Semaphore(TITLE_LOOKUPS_AT_ONCE)

    async def title_of(video_id: str) -> tuple[str, str | None]:
        async with gate:
            try:
                lesson = await catalogue.get_lesson(video_id)
            except CatalogueUnavailable:
                return video_id, None
        return video_id, None if lesson is None else lesson.title

    pairs = await asyncio.gather(*(title_of(video_id) for video_id in video_ids))
    return {video_id: title for video_id, title in pairs if title is not None}
