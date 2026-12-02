from typing import Literal

from ai_service.db.models import AssetStatus, LessonAsset

CaptionsStatus = Literal["PENDING", "PROCESSING", "READY", "NO_AUDIO", "FAILED"]


def captions_status(asset: LessonAsset | None) -> CaptionsStatus:
    """What a viewer sees: captions are READY as soon as a transcript exists, even while the lesson is
    re-indexed; an asset not yet created, or removed ahead of a new version, is still PENDING."""
    if asset is None or asset.status == AssetStatus.REMOVED:
        return "PENDING"
    if asset.status == AssetStatus.NO_AUDIO:
        return "NO_AUDIO"
    if asset.transcript_at is not None:
        return "READY"
    if asset.status == AssetStatus.FAILED:
        return "FAILED"
    if asset.status == AssetStatus.PROCESSING:
        return "PROCESSING"
    return "PENDING"
