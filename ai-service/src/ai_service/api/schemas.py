"""Response bodies (SYSTEM_DESIGN.md §15). Field names are camelCase on the wire."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel

from ai_service.captions import CaptionsStatus


class _Body(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, validate_by_name=True, validate_by_alias=True)


class TranscriptSegmentOut(_Body):
    start_ms: int
    end_ms: int
    text: str


class TranscriptOut(_Body):
    status: CaptionsStatus
    segments: list[TranscriptSegmentOut]
    summary: None = None  # the lesson summary arrives with Phase 2a


class LessonStatusOut(_Body):
    video_id: str
    status: CaptionsStatus
    error_code: str | None
    updated_at: datetime


class CourseLessonStatusesOut(_Body):
    lessons: list[LessonStatusOut]


class OverviewCountsOut(_Body):
    pending: int
    processing: int
    ready: int
    no_audio: int
    failed: int


class FailedLessonOut(_Body):
    video_id: str
    course_id: str
    title: str | None
    error_code: str | None
    error_message: str | None
    attempts: int
    updated_at: datetime


class LessonsOverviewOut(_Body):
    counts: OverviewCountsOut
    oldest_waiting_since: datetime | None
    failed_lessons: list[FailedLessonOut]


class OverviewOut(_Body):
    lessons: LessonsOverviewOut


class ReprocessOut(_Body):
    video_id: str
    status: Literal["PENDING"]


class ReconcileOut(_Body):
    scanned: int
    queued: int
    reindexed: int
    removed: int
