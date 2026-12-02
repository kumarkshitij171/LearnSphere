"""captions_status: what a viewer is told for every ingestion state."""

from datetime import UTC, datetime

import pytest

from ai_service.captions import CaptionsStatus, captions_status
from ai_service.db.models import AssetStatus, LessonAsset

TRANSCRIBED_AT = datetime(2026, 12, 2, 10, 5, tzinfo=UTC)


def test_a_lesson_not_queued_yet_is_pending() -> None:
    assert captions_status(None) == "PENDING"


@pytest.mark.parametrize(
    ("status", "transcribed", "expected"),
    [
        (AssetStatus.PENDING, False, "PENDING"),
        (AssetStatus.PROCESSING, False, "PROCESSING"),
        (AssetStatus.FAILED, False, "FAILED"),
        (AssetStatus.NO_AUDIO, False, "NO_AUDIO"),
        (AssetStatus.READY, True, "READY"),
        (AssetStatus.PENDING, True, "READY"),
        (AssetStatus.PROCESSING, True, "READY"),
        (AssetStatus.FAILED, True, "READY"),
        (AssetStatus.REMOVED, False, "PENDING"),
        (AssetStatus.REMOVED, True, "PENDING"),
    ],
    ids=[
        "queued",
        "transcribing",
        "failed",
        "no-audio",
        "ready",
        "requeued-to-re-index",
        "re-indexing",
        "indexing-failed-after-the-transcript",
        "removed",
        "removed-ahead-of-a-new-version",
    ],
)
def test_captions_status(status: AssetStatus, transcribed: bool, expected: CaptionsStatus) -> None:
    asset = LessonAsset(status=status, transcript_at=TRANSCRIBED_AT if transcribed else None)
    assert captions_status(asset) == expected
