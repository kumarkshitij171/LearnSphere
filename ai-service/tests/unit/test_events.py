"""parse_event against the envelope the backend's publishVideoLifecycle writes."""

import json
from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import ValidationError

from ai_service.ingest.events import VideoReady, VideoRemoved, parse_event

# As backend/tests/unit/kafka.service.test.ts pins them.
READY: dict[str, Any] = {
    "eventId": "5f2b7c1e-8d4a-4e6b-9c3f-1a2b3c4d5e6f",
    "eventType": "video.ready",
    "occurredAt": "2026-12-02T10:00:01.234Z",
    "tenantId": "learnsphere",
    "videoId": "vid-1",
    "courseId": "course-1",
    "readyAt": "2026-12-02T10:00:00.000Z",
    "hlsMasterPath": "vid-1/master.m3u8",
    "duration": 62,
}
REMOVED: dict[str, Any] = {
    "eventId": "0c9d8e7f-6a5b-4c3d-2e1f-0a9b8c7d6e5f",
    "eventType": "video.removed",
    "occurredAt": "2026-12-02T11:00:00.000Z",
    "tenantId": "learnsphere",
    "videoId": "vid-2",
    "courseId": "course-1",
    "reason": "DELETED",
}


def record(event: dict[str, Any]) -> bytes:
    return json.dumps(event).encode()


def without(event: dict[str, Any], field: str) -> dict[str, Any]:
    return {key: value for key, value in event.items() if key != field}


def test_parses_a_video_ready_event() -> None:
    assert parse_event(record(READY)) == VideoReady(
        event_id=READY["eventId"],
        event_type="video.ready",
        occurred_at=datetime(2026, 12, 2, 10, 0, 1, 234_000, tzinfo=UTC),
        tenant_id="learnsphere",
        video_id="vid-1",
        course_id="course-1",
        ready_at=datetime(2026, 12, 2, 10, tzinfo=UTC),
        hls_master_path="vid-1/master.m3u8",
        duration=62,
    )


def test_a_ready_event_may_carry_no_course_or_duration() -> None:
    event = parse_event(record({**READY, "courseId": None, "duration": None}))
    assert isinstance(event, VideoReady)
    assert event.course_id is None
    assert event.duration is None


@pytest.mark.parametrize("reason", ["DELETED", "REPLACED", "RETRANSCODE"])
def test_parses_a_video_removed_event(reason: str) -> None:
    assert parse_event(record({**REMOVED, "reason": reason})) == VideoRemoved(
        event_id=REMOVED["eventId"],
        event_type="video.removed",
        occurred_at=datetime(2026, 12, 2, 11, tzinfo=UTC),
        tenant_id="learnsphere",
        video_id="vid-2",
        course_id="course-1",
        reason=reason,
    )


def test_fields_added_later_are_ignored() -> None:
    assert isinstance(parse_event(record({**READY, "thumbnailPath": "vid-1/poster.jpg"})), VideoReady)


@pytest.mark.parametrize("event_type", ["video.uploaded", "video.renamed", "course.deleted"])
def test_an_event_type_this_service_does_not_use_is_none(event_type: str) -> None:
    assert parse_event(record({**READY, "eventType": event_type})) is None


def test_a_record_without_a_value_is_malformed() -> None:
    with pytest.raises(ValueError, match="no value"):
        parse_event(None)


@pytest.mark.parametrize("raw", [b"{", b"video.ready", b""])
def test_a_record_that_is_not_json_is_malformed(raw: bytes) -> None:
    with pytest.raises(json.JSONDecodeError):
        parse_event(raw)


def test_a_record_that_is_not_utf8_is_malformed() -> None:
    with pytest.raises(UnicodeDecodeError):
        parse_event(b'{"eventType": "video.ready\x80"}')


@pytest.mark.parametrize("raw", [b"[]", b'"video.ready"', b"null", b"42"])
def test_json_that_is_not_an_object_is_malformed(raw: bytes) -> None:
    with pytest.raises(ValueError, match="not a JSON object"):
        parse_event(raw)


@pytest.mark.parametrize(
    ("event", "field"),
    [
        (without(READY, "readyAt"), "readyAt"),
        ({**READY, "readyAt": None}, "readyAt"),
        ({**READY, "readyAt": "yesterday"}, "readyAt"),
        (without(READY, "hlsMasterPath"), "hlsMasterPath"),
        (without(READY, "occurredAt"), "occurredAt"),
        (without(READY, "videoId"), "videoId"),
        ({**READY, "videoId": ""}, "videoId"),
        ({**READY, "videoId": "v" * 65}, "videoId"),
        (without(REMOVED, "reason"), "reason"),
    ],
)
def test_a_known_event_with_a_missing_or_bad_field_is_malformed(event: dict[str, Any], field: str) -> None:
    with pytest.raises(ValidationError, match=field):
        parse_event(record(event))


@pytest.mark.parametrize("event", [READY, REMOVED], ids=["ready", "removed"])
@pytest.mark.parametrize("field", ["videoId", "courseId"])
@pytest.mark.parametrize(
    "value", ["../etc", "a/b", "a" * 65, "", "vid 1", "vid.1", "vid-1\n", "vidé"], ids=repr
)
def test_an_id_outside_the_id_pattern_is_malformed(event: dict[str, Any], field: str, value: str) -> None:
    # A video id also names the job's work dir, so it is checked as the api checks it.
    with pytest.raises(ValueError, match=field):
        parse_event(record({**event, field: value}))


@pytest.mark.parametrize(
    "value", ["6f1c2a9e-1b7d-4c3e-9a51-2f0d8e7b4c10", "cm4a1course00000000000001", "A_z-9", "a" * 64]
)
def test_uuids_cuids_and_every_id_in_the_pattern_are_read(value: str) -> None:
    event = parse_event(record({**READY, "videoId": value, "courseId": value}))
    assert event is not None
    assert (event.video_id, event.course_id) == (value, value)


@pytest.mark.parametrize("tenant", ["learnsphere", "acme-2", "0", "a" * 64, None])
def test_a_tenant_in_the_tenant_pattern_is_read(tenant: str | None) -> None:
    event = parse_event(record({**READY, "tenantId": tenant}))
    assert event is not None
    assert event.tenant_id == tenant


@pytest.mark.parametrize(
    "tenant", ["", "Acme", "-acme", "acme_2", "acme corp", "a" * 65, "../x", "learnsphere\n"], ids=repr
)
def test_a_tenant_outside_the_tenant_pattern_is_malformed(tenant: str) -> None:
    with pytest.raises(ValueError, match="tenantId"):
        parse_event(record({**READY, "tenantId": tenant}))


@pytest.mark.parametrize(
    "raw",
    [b"[" * 100_000 + b"]" * 100_000, b'{"a":' * 100_000 + b"1" + b"}" * 100_000],
    ids=["arrays", "objects"],
)
def test_a_record_nested_too_deeply_is_malformed_not_a_crash(raw: bytes) -> None:
    with pytest.raises(ValueError, match="nests too deeply"):
        parse_event(raw)
