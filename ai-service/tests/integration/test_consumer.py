"""One `video.lifecycle` record through the consumer, against a real database (SYSTEM_DESIGN.md §6.1)."""

import asyncio
import json
import math
from dataclasses import dataclass

import pytest

from ai_service.db.engine import SessionFactory, create_engine, session_factory
from ai_service.db.models import AssetStatus
from ai_service.ingest import consumer as consumer_module
from ai_service.ingest.consumer import LifecycleConsumer
from ai_service.ingest.events import LifecycleEvent
from ai_service.ingest.lifecycle import Outcome, apply_event
from tests.integration.support import COURSE_ID, LESSON, SETTINGS, V1, fetch, scalar

pytestmark = pytest.mark.integration

UNREACHABLE = "postgresql+asyncpg://ai:ai@127.0.0.1:1/ai"


@dataclass(frozen=True)
class Record:
    """The fields of an aiokafka ConsumerRecord the consumer reads."""

    value: bytes | None
    topic: str = "video.lifecycle"
    partition: int = 0
    offset: int = 0


def ready_record(**changes: object) -> Record:
    event = {
        "eventId": "5f0c6d1e-2f7a-4f43-9a52-2d3c9f1b7e10",
        "eventType": "video.ready",
        "occurredAt": "2026-11-24T10:00:00Z",
        "videoId": LESSON,
        "courseId": COURSE_ID,
        "readyAt": "2026-11-24T10:00:00Z",
        "hlsMasterPath": f"{LESSON}/master.m3u8",
        "duration": 754,
        **changes,
    }
    return Record(json.dumps(event).encode())


@pytest.mark.parametrize(
    ("duration", "stored"),
    [(754, 754_000), (3_000_000, None), (math.nan, None)],
    ids=["seconds", "past-int4", "nan"],
)
async def test_a_ready_record_is_written_and_wakes_the_runners(
    sessions: SessionFactory, duration: float, stored: int | None
) -> None:
    woken = asyncio.Event()
    consumer = LifecycleConsumer(SETTINGS, sessions, woken.set)

    assert await consumer._handle(ready_record(duration=duration), asyncio.Event()) is True

    row = await fetch(sessions)
    assert (row.status, row.source_version, row.duration_ms) == (AssetStatus.PENDING, V1, stored)
    assert woken.is_set()


@pytest.mark.parametrize(
    "record",
    [
        Record(b"{not json"),
        ready_record(videoId="../lesson-1"),
        ready_record(hlsMasterPath=f"{LESSON}/\u0000master.m3u8"),
    ],
    ids=["malformed", "id-outside-the-pattern", "refused-by-postgres"],
)
async def test_a_record_that_can_never_be_written_is_skipped(
    sessions: SessionFactory, record: Record
) -> None:
    woken = asyncio.Event()
    consumer = LifecycleConsumer(SETTINGS, sessions, woken.set)

    assert await consumer._handle(record, asyncio.Event()) is True

    assert await scalar(sessions, "SELECT count(*) FROM ai.lesson_assets") == 0
    assert not woken.is_set()


async def test_an_unreachable_database_holds_the_record_until_stopped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stop = asyncio.Event()
    attempts = 0

    async def attempt(sessions: SessionFactory, event: LifecycleEvent, default_tenant: str) -> Outcome:
        nonlocal attempts
        attempts += 1
        if attempts == 3:
            stop.set()
        return await apply_event(sessions, event, default_tenant)

    monkeypatch.setattr(consumer_module, "RETRY_SECONDS", 0.01)
    monkeypatch.setattr(consumer_module, "apply_event", attempt)
    engine = create_engine(UNREACHABLE)
    woken = asyncio.Event()
    try:
        handled = await LifecycleConsumer(SETTINGS, session_factory(engine), woken.set)._handle(
            ready_record(), stop
        )
    finally:
        await engine.dispose()

    assert (handled, attempts, woken.is_set()) == (False, 3, False)
