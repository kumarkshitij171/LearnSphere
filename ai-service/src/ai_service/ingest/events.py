"""The `video.lifecycle` topic, produced by the backend (its SYSTEM_DESIGN.md Part VI). Additive-only."""

import json
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter
from pydantic.alias_generators import to_camel

from ai_service.catalogue.schemas import ID_PATTERN

VIDEO_READY = "video.ready"
VIDEO_REMOVED = "video.removed"
TENANT_PATTERN = r"^[a-z0-9][a-z0-9-]{0,63}$"


class _Event(BaseModel):
    # Ids are checked here as the api checks them: a video id also names the job's work dir.
    model_config = ConfigDict(
        alias_generator=to_camel, validate_by_name=True, validate_by_alias=True, extra="ignore", frozen=True
    )

    event_id: str | None = None
    occurred_at: datetime
    tenant_id: str | None = Field(default=None, pattern=TENANT_PATTERN)
    video_id: str = Field(pattern=ID_PATTERN)
    course_id: str | None = Field(default=None, pattern=ID_PATTERN)


class VideoReady(_Event):
    """A lesson finished transcoding: its content is new. `ready_at` is the content version (D2)."""

    event_type: Literal["video.ready"]
    ready_at: datetime
    hls_master_path: str
    duration: float | None = None


class VideoRemoved(_Event):
    """A lesson's content is gone (DELETED) or about to change (REPLACED, RETRANSCODE)."""

    event_type: Literal["video.removed"]
    reason: str


LifecycleEvent = VideoReady | VideoRemoved

_EVENTS: TypeAdapter[LifecycleEvent] = TypeAdapter(
    Annotated[LifecycleEvent, Field(discriminator="event_type")]
)


def parse_event(raw: bytes | None) -> LifecycleEvent | None:
    """The event in a Kafka record, or None for an event type this service does not use.

    Raises ValueError for a malformed record.
    """
    if raw is None:
        raise ValueError("the record has no value")
    try:
        data = json.loads(raw)
    except RecursionError as exc:
        raise ValueError("the record nests too deeply") from exc
    if not isinstance(data, dict):
        raise ValueError("the record is not a JSON object")
    if data.get("eventType") not in (VIDEO_READY, VIDEO_REMOVED):
        return None
    return _EVENTS.validate_python(data)
