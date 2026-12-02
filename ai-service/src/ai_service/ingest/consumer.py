import asyncio
import logging
from collections.abc import Callable
from typing import Any

from aiokafka import AIOKafkaConsumer
from aiokafka.errors import CommitFailedError, IllegalStateError, KafkaError

from ai_service.config import Settings
from ai_service.db.engine import SessionFactory, is_connection_error
from ai_service.ingest.events import parse_event
from ai_service.ingest.lifecycle import Outcome, apply_event
from ai_service.waits import sleep_or_stop

log = logging.getLogger(__name__)

RETRY_SECONDS = 5.0


class LifecycleConsumer:
    """Kafka is a hint, not the queue (D3): each event only records work in Postgres.

    Offsets are committed after the batch's rows are written. A database outage holds the record and
    retries it, so an event is never dropped for that; a record that can never be written (malformed,
    or refused by Postgres itself) is logged and skipped, and reconcile repairs what it described.
    """

    def __init__(self, settings: Settings, sessions: SessionFactory, on_queued: Callable[[], None]) -> None:
        self._settings = settings
        self._sessions = sessions
        self._on_queued = on_queued

    async def run(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            consumer = await self._start(stop)
            if consumer is None:
                return
            try:
                await self._consume(consumer, stop)
            except KafkaError as exc:
                log.warning("The Kafka consumer failed (%s); restarting in %.0fs", exc, RETRY_SECONDS)
            else:
                return
            finally:
                await consumer.stop()
            await sleep_or_stop(stop, RETRY_SECONDS)

    async def _start(self, stop: asyncio.Event) -> Any:
        topic = self._settings.kafka_topic_video_lifecycle
        while not stop.is_set():
            consumer = AIOKafkaConsumer(
                topic,
                bootstrap_servers=self._settings.kafka_bootstrap_servers,
                group_id=self._settings.kafka_group_id,
                client_id="ai-service",
                enable_auto_commit=False,
                auto_offset_reset="earliest",
            )
            try:
                await consumer.start()
            except KafkaError as exc:
                await consumer.stop()
                log.warning("Kafka unavailable (%s); retrying in %.0fs", exc, RETRY_SECONDS)
                await sleep_or_stop(stop, RETRY_SECONDS)
                continue
            log.info("Consuming %s as group %s", topic, self._settings.kafka_group_id)
            return consumer
        return None

    async def _consume(self, consumer: Any, stop: asyncio.Event) -> None:
        while not stop.is_set():
            batches: dict[Any, list[Any]] = await consumer.getmany(timeout_ms=1000, max_records=100)
            for records in batches.values():
                for record in records:
                    if not await self._handle(record, stop):
                        return
            if batches:
                await self._commit(consumer)

    @staticmethod
    async def _commit(consumer: Any) -> None:
        try:
            await consumer.commit()
        except (CommitFailedError, IllegalStateError) as exc:
            # The group rebalanced: a replica came or went, or a long database outage outlived the poll
            # interval. The batch is delivered again, and applying it again changes nothing.
            log.warning("Could not commit the batch (%s); it will be delivered again", exc)

    async def _handle(self, record: Any, stop: asyncio.Event) -> bool:
        """Apply one record; False only when stopping before it could be written."""
        where = f"{record.topic}[{record.partition}]@{record.offset}"
        try:
            event = parse_event(record.value)
        except ValueError as exc:
            log.warning("Skipping a malformed record at %s: %s", where, exc)
            return True
        if event is None:
            return True
        while True:
            try:
                outcome = await apply_event(self._sessions, event, self._settings.default_tenant)
            except Exception as exc:
                if not is_connection_error(exc):
                    log.exception("Skipping %s at %s: it cannot be recorded", event.event_type, where)
                    return True
                log.warning(
                    "Could not record %s for %s (%s); retrying", event.event_type, event.video_id, exc
                )
                if await sleep_or_stop(stop, RETRY_SECONDS):
                    return False
                continue
            log.info("%s %s: %s", event.event_type, event.video_id, outcome)
            if outcome is Outcome.QUEUED:
                self._on_queued()
            return True
