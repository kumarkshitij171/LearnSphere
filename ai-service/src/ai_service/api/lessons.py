from fastapi import APIRouter, Response

from ai_service.api.deps import State, VideoId
from ai_service.api.schemas import TranscriptOut, TranscriptSegmentOut
from ai_service.auth.deps import OptionalContext
from ai_service.captions import captions_status
from ai_service.db.models import AssetStatus
from ai_service.db.repos import assets, transcripts
from ai_service.errors import AppError, ErrorCode
from ai_service.ingest.lifecycle import version_of

router = APIRouter(prefix="/lessons", tags=["lessons"])


@router.get("/{video_id}/transcript", response_model=TranscriptOut)
async def get_transcript(
    video_id: VideoId, context: OptionalContext, state: State, response: Response
) -> TranscriptOut:
    """Captions and the transcript, for anyone who can watch the lesson (SYSTEM_DESIGN.md §11.2)."""
    response.headers["Cache-Control"] = "private, no-store"
    lesson = await state.catalogue.get_lesson(video_id)
    if lesson is None:
        raise AppError(ErrorCode.NOT_FOUND, "Lesson not found")
    if not await state.access.can_watch(context.tenant_id, context.user, lesson):
        if context.user is None:
            raise AppError(ErrorCode.AUTH, "Sign in to watch this lesson.")
        raise AppError(ErrorCode.FORBIDDEN, "You don't have access to this lesson.")
    version = version_of(context.tenant_id, lesson)
    if version is None:
        raise AppError(ErrorCode.LESSON_NOT_READY, "This lesson is not ready yet.")

    async with state.sessions() as session:
        asset = await assets.get(session, version.key)
        current = (
            asset is not None
            and asset.status != AssetStatus.REMOVED
            and asset.source_version == version.source_version
        )
        status = captions_status(asset) if current else "PENDING"
        segments = await transcripts.list_segments(session, version.key) if status == "READY" else []

    if asset is None or (
        asset.status == AssetStatus.REMOVED or asset.source_version < version.source_version
    ):
        # A lost event left this version unqueued: queue it now rather than wait for reconcile.
        async with state.sessions.begin() as session:
            await assets.enqueue_version(session, version, revive=True)

    return TranscriptOut(
        status=status,
        segments=[TranscriptSegmentOut(start_ms=s.start_ms, end_ms=s.end_ms, text=s.text) for s in segments],
    )
