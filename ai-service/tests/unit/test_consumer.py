"""LifecycleConsumer over a stand-in Kafka consumer, apply_event and sleep: no broker, no database (D3)."""

import asyncio
import json
import logging
from collections.abc import Sequence
from dataclasses import dataclass, field

import pytest
from aiokafka.errors import CommitFailedError, IllegalStateError, KafkaConnectionError
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.ext.asyncio import async_sessionmaker

from ai_service.ingest import consumer
from ai_service.ingest.consumer import RETRY_SECONDS, LifecycleConsumer
from ai_service.ingest.events import LifecycleEvent
from ai_service.ingest.lifecycle import Outcome
from tests.factories import make_settings

TOPIC = "video.lifecycle"
LOGGER = "ai_service.ingest.consumer"


@dataclass(frozen=True)
class Record:
    """What the consumer reads of an aiokafka ConsumerRecord."""

    offset: int
    value: bytes | None
    topic: str = TOPIC
    partition: int = 0


def ready(offset: int, **changes: object) -> Record:
    """A video.ready record for lesson vid-{offset}, as the backend publishes it."""
    body = {
        "eventId": f"event-{offset}",
        "eventType": "video.ready",
        "occurredAt": "2026-12-02T10:00:01.234Z",
        "tenantId": "learnsphere",
        "videoId": f"vid-{offset}",
        "courseId": "course-1",
        "readyAt": "2026-12-02T10:00:00.000Z",
        "hlsMasterPath": f"vid-{offset}/master.m3u8",
        "duration": 62,
        **changes,
    }
    return Record(offset, json.dumps(body).encode())


@dataclass
class Script:
    """What one consumer does: fail to start, deliver batches (or raise), fail commits."""

    polls: list[list[Record] | Exception] = field(default_factory=list)
    start_error: Exception | None = None
    commit_errors: list[Exception] = field(default_factory=list)


class FakeKafkaConsumer:
    """AIOKafkaConsumer's start, getmany, commit and stop; once its polls run out it stops the run."""

    def __init__(
        self, stop: asyncio.Event, script: Script, topics: tuple[str, ...], options: dict[str, object]
    ) -> None:
        self._stop = stop
        self._script = script
        self.topics = topics
        self.options = options
        self.calls: list[str] = []

    async def start(self) -> None:
        self.calls.append("start")
        if self._script.start_error is not None:
            raise self._script.start_error

    async def getmany(self, *, timeout_ms: int, max_records: int) -> dict[tuple[str, int], list[Record]]:
        if not self._script.polls:
            self._stop.set()
            return {}
        poll = self._script.polls.pop(0)
        if isinstance(poll, Exception):
            raise poll
        return {(TOPIC, 0): poll}

    async def commit(self) -> None:
        self.calls.append("commit")
        if self._script.commit_errors:
            raise self._script.commit_errors.pop(0)

    async def stop(self) -> None:
        self.calls.append("stop")


class FakeKafka:
    """Patched in for AIOKafkaConsumer: the n-th consumer built plays the n-th script."""

    def __init__(self, stop: asyncio.Event, scripts: Sequence[Script]) -> None:
        self._stop = stop
        self._scripts = list(scripts)
        self.built: list[FakeKafkaConsumer] = []

    def __call__(self, *topics: str, **options: object) -> FakeKafkaConsumer:
        script = self._scripts.pop(0) if self._scripts else Script()
        built = FakeKafkaConsumer(self._stop, script, topics, options)
        self.built.append(built)
        return built


class FakeApply:
    """Stands in for apply_event: records each lesson it is given and answers in turn (QUEUED when out)."""

    def __init__(self, answers: Sequence[Outcome | Exception]) -> None:
        self._answers = list(answers)
        self.applied: list[str] = []

    async def __call__(self, sessions: object, event: LifecycleEvent, default_tenant: str) -> Outcome:
        self.applied.append(event.video_id)
        answer = self._answers.pop(0) if self._answers else Outcome.QUEUED
        if isinstance(answer, Exception):
            raise answer
        return answer


class FakeSleep:
    """Stands in for sleep_or_stop: records each wait and returns at once, setting stop on the n-th."""

    def __init__(self, stop_on: int | None) -> None:
        self._stop_on = stop_on
        self.waits: list[float] = []

    async def __call__(self, stop: asyncio.Event, seconds: float) -> bool:
        self.waits.append(seconds)
        if len(self.waits) == self._stop_on:
            stop.set()
        return stop.is_set()


@dataclass
class Rig:
    stop: asyncio.Event
    kafka: FakeKafka
    apply: FakeApply
    sleep: FakeSleep
    woken: list[str] = field(default_factory=list)

    def wake(self) -> None:
        self.woken.append("wake")

    async def run(self) -> None:
        lifecycle = LifecycleConsumer(make_settings(), async_sessionmaker(), self.wake)
        async with asyncio.timeout(5):
            await lifecycle.run(self.stop)

    def calls(self) -> list[list[str]]:
        return [built.calls for built in self.kafka.built]


def rig(
    monkeypatch: pytest.MonkeyPatch,
    *scripts: Script,
    answers: Sequence[Outcome | Exception] = (),
    stop_on_wait: int | None = None,
) -> Rig:
    stop = asyncio.Event()
    installed = Rig(stop, FakeKafka(stop, scripts), FakeApply(answers), FakeSleep(stop_on_wait))
    monkeypatch.setattr(consumer, "AIOKafkaConsumer", installed.kafka)
    monkeypatch.setattr(consumer, "apply_event", installed.apply)
    monkeypatch.setattr(consumer, "sleep_or_stop", installed.sleep)
    return installed


def connection_lost() -> OperationalError:
    return OperationalError("INSERT", {}, Exception("server closed the connection unexpectedly"))


async def test_each_batch_is_applied_in_order_then_committed(monkeypatch: pytest.MonkeyPatch) -> None:
    kafka = rig(monkeypatch, Script(polls=[[ready(0), ready(1)], [ready(2)]]))
    await kafka.run()
    assert kafka.apply.applied == ["vid-0", "vid-1", "vid-2"]
    assert kafka.calls() == [["start", "commit", "commit", "stop"]]
    assert kafka.sleep.waits == []


async def test_offsets_are_committed_by_hand_from_the_earliest(monkeypatch: pytest.MonkeyPatch) -> None:
    kafka = rig(monkeypatch)
    await kafka.run()
    (built,) = kafka.kafka.built
    assert built.topics == (TOPIC,)
    assert {key: built.options[key] for key in ("group_id", "enable_auto_commit", "auto_offset_reset")} == {
        "group_id": "ai-service",
        "enable_auto_commit": False,
        "auto_offset_reset": "earliest",
    }


async def test_a_kafka_failure_restarts_the_consumer(monkeypatch: pytest.MonkeyPatch) -> None:
    kafka = rig(monkeypatch, Script(polls=[KafkaConnectionError()]), Script(polls=[[ready(0)]]))
    await kafka.run()
    assert kafka.calls() == [["start", "stop"], ["start", "commit", "stop"]]
    assert kafka.sleep.waits == [RETRY_SECONDS]
    assert kafka.apply.applied == ["vid-0"]


async def test_a_commit_that_fails_otherwise_restarts_the_consumer(monkeypatch: pytest.MonkeyPatch) -> None:
    kafka = rig(monkeypatch, Script(polls=[[ready(0)]], commit_errors=[KafkaConnectionError()]))
    await kafka.run()
    assert kafka.calls() == [["start", "commit", "stop"], ["start", "stop"]]
    assert kafka.sleep.waits == [RETRY_SECONDS]


async def test_kafka_unavailable_at_start_is_retried_with_a_fresh_consumer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    kafka = rig(monkeypatch, Script(start_error=KafkaConnectionError()), Script(polls=[[ready(0)]]))
    await kafka.run()
    assert kafka.calls() == [["start", "stop"], ["start", "commit", "stop"]]
    assert kafka.sleep.waits == [RETRY_SECONDS]
    assert kafka.apply.applied == ["vid-0"]


async def test_stopping_while_kafka_is_unavailable_ends_the_run(monkeypatch: pytest.MonkeyPatch) -> None:
    kafka = rig(monkeypatch, Script(start_error=KafkaConnectionError()), stop_on_wait=1)
    await kafka.run()
    assert kafka.calls() == [["start", "stop"]]
    assert kafka.apply.applied == []


@pytest.mark.parametrize("error", [CommitFailedError(), IllegalStateError()], ids=repr)
async def test_a_commit_lost_to_a_rebalance_is_logged_and_consuming_goes_on(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, error: Exception
) -> None:
    kafka = rig(monkeypatch, Script(polls=[[ready(0)], [ready(1)]], commit_errors=[error]))
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        await kafka.run()
    assert kafka.calls() == [["start", "commit", "commit", "stop"]]
    assert kafka.apply.applied == ["vid-0", "vid-1"]
    assert kafka.sleep.waits == []
    assert "Could not commit the batch" in caplog.text


async def test_a_connection_error_holds_the_record_and_retries_it(monkeypatch: pytest.MonkeyPatch) -> None:
    kafka = rig(
        monkeypatch,
        Script(polls=[[ready(0), ready(1)]]),
        answers=[connection_lost(), ConnectionRefusedError(61, "Connection refused")],
    )
    await kafka.run()
    assert kafka.apply.applied == ["vid-0", "vid-0", "vid-0", "vid-1"]
    assert kafka.sleep.waits == [RETRY_SECONDS, RETRY_SECONDS]
    assert kafka.calls() == [["start", "commit", "stop"]]
    assert kafka.woken == ["wake", "wake"]


async def test_stopping_while_a_record_waits_to_be_retried_leaves_its_batch_uncommitted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    kafka = rig(
        monkeypatch, Script(polls=[[ready(0), ready(1)]]), answers=[connection_lost()], stop_on_wait=1
    )
    await kafka.run()
    assert kafka.apply.applied == ["vid-0"]
    assert kafka.calls() == [["start", "stop"]]
    assert kafka.woken == []


@pytest.mark.parametrize(
    "error",
    [IntegrityError("INSERT", {}, Exception("duplicate key value")), ValueError("not a database error")],
    ids=["integrity", "value"],
)
async def test_a_record_that_can_never_be_written_is_logged_and_skipped(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, error: Exception
) -> None:
    kafka = rig(monkeypatch, Script(polls=[[ready(0), ready(1)]]), answers=[error])
    with caplog.at_level(logging.ERROR, logger=LOGGER):
        await kafka.run()
    assert kafka.apply.applied == ["vid-0", "vid-1"]
    assert kafka.sleep.waits == []
    assert kafka.calls() == [["start", "commit", "stop"]]
    assert kafka.woken == ["wake"]
    (logged,) = caplog.records
    assert logged.getMessage() == f"Skipping video.ready at {TOPIC}[0]@0: it cannot be recorded"
    assert logged.exc_info is not None


@pytest.mark.parametrize(
    "value",
    [b"{", None, b"[]", ready(0, videoId="../etc").value, ready(0, readyAt="yesterday").value],
    ids=["not-json", "no-value", "not-an-object", "bad-id", "bad-field"],
)
async def test_a_malformed_record_is_logged_and_skipped(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, value: bytes | None
) -> None:
    kafka = rig(monkeypatch, Script(polls=[[Record(0, value), ready(1)]]))
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        await kafka.run()
    assert kafka.apply.applied == ["vid-1"]
    assert kafka.calls() == [["start", "commit", "stop"]]
    assert f"Skipping a malformed record at {TOPIC}[0]@0" in caplog.text


async def test_an_event_type_this_service_does_not_use_is_passed_over_quietly(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    kafka = rig(monkeypatch, Script(polls=[[ready(0, eventType="video.uploaded"), ready(1)]]))
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        await kafka.run()
    assert kafka.apply.applied == ["vid-1"]
    assert kafka.calls() == [["start", "commit", "stop"]]
    assert caplog.records == []


@pytest.mark.parametrize("outcome", list(Outcome))
async def test_only_a_queued_outcome_wakes_the_job_runners(
    monkeypatch: pytest.MonkeyPatch, outcome: Outcome
) -> None:
    kafka = rig(monkeypatch, Script(polls=[[ready(0)]]), answers=[outcome])
    await kafka.run()
    assert kafka.woken == (["wake"] if outcome is Outcome.QUEUED else [])
