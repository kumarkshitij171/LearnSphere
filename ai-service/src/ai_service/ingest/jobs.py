"""The job runner: claims a lesson from Postgres and runs its stages (SYSTEM_DESIGN.md §7.1).

TRANSCRIBE → INDEX, each idempotent and stamped, so a crash resumes at the first missing stage.
GENERATE (summaries, questions) arrives with Phase 2a.
"""

import asyncio
import functools
import logging
import shutil
from collections.abc import Awaitable, Callable
from concurrent.futures import Executor
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from ai_service.catalogue.client import Catalogue, CatalogueUnavailable
from ai_service.catalogue.schemas import CatalogueLesson
from ai_service.db.engine import SessionFactory
from ai_service.db.models import AssetErrorCode, AssetStatus, LessonAsset
from ai_service.db.repos import assets, transcripts
from ai_service.db.repos.assets import key_of
from ai_service.ingest.audio import CorruptMedia, LessonAudio, NoAudio, SourceMissing
from ai_service.ingest.chunk import INDEX_VERSION, chunk_segments, clamp_to_duration
from ai_service.ingest.embed import Embedder
from ai_service.ingest.lifecycle import version_of
from ai_service.ingest.transcribe import Transcriber, build_prompt
from ai_service.ingest.types import Segment
from ai_service.waits import sleep_or_stop

log = logging.getLogger(__name__)

RETRY_DELAYS = (timedelta(minutes=1), timedelta(minutes=5), timedelta(minutes=30))
MAX_ATTEMPTS = len(RETRY_DELAYS) + 1
IDLE_POLL_SECONDS = 10.0
DB_RETRY_SECONDS = 5.0
MESSAGE_MAX_CHARS = 500


class Superseded(Exception):
    """The asset changed while the job ran (removed, a newer version, or the lease lost): drop the work."""


class LessonGone(Exception):
    """The catalogue no longer has this version READY: deleted, or being replaced."""


@dataclass(frozen=True, slots=True)
class Pipeline:
    sessions: SessionFactory
    catalogue: Catalogue
    audio: LessonAudio
    transcriber: Transcriber
    embedder: Embedder
    executor: Executor
    work_dir: Path
    lease: timedelta


def _message(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"[:MESSAGE_MAX_CHARS]


class JobRunner:
    def __init__(self, pipeline: Pipeline, owner: str, wake: asyncio.Event) -> None:
        self._p = pipeline
        self._owner = owner
        self._wake = wake

    async def run(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            self._wake.clear()
            try:
                async with self._p.sessions.begin() as session:
                    job = await assets.claim_next(session, self._owner, self._p.lease)
            except (SQLAlchemyError, OSError) as exc:
                log.warning("Could not claim a job (%s); retrying", exc)
                await sleep_or_stop(stop, DB_RETRY_SECONDS)
                continue
            if job is None:
                await self._idle(stop)
                continue
            await self.run_job(job)

    async def _idle(self, stop: asyncio.Event) -> None:
        stopping = asyncio.ensure_future(stop.wait())
        woken = asyncio.ensure_future(self._wake.wait())
        try:
            await asyncio.wait(
                {stopping, woken}, timeout=IDLE_POLL_SECONDS, return_when=asyncio.FIRST_COMPLETED
            )
        finally:
            stopping.cancel()
            woken.cancel()

    async def run_job(self, job: LessonAsset) -> None:
        video = job.video_id
        if job.attempts > MAX_ATTEMPTS:
            await self._settle(
                lambda s: assets.fail(s, job, AssetErrorCode.GAVE_UP, "the worker stopped on it repeatedly")
            )
            return
        log.info("Processing %s (attempt %d)", video, job.attempts)
        heartbeat = asyncio.create_task(self._keep_lease(job))
        try:
            status = await self._process(job)
            await self._settle(lambda s: assets.finish(s, job, status))
            log.info("%s is %s", video, status)
        except Superseded:
            log.info("%s changed while it was processed; its result was dropped", video)
        except LessonGone:
            await self._settle(lambda s: assets.remove_if_not_newer(s, key_of(job), job.source_version))
            log.info("%s is no longer READY in the catalogue; marked removed", video)
        except SourceMissing as exc:
            await self._fail(job, AssetErrorCode.SOURCE_MISSING, exc)
        except CorruptMedia as exc:
            await self._fail(job, AssetErrorCode.CORRUPT_MEDIA, exc)
        except asyncio.CancelledError:
            await asyncio.shield(self._settle(lambda s: assets.release(s, job)))
            raise
        except Exception as exc:
            await self._retry_or_give_up(job, exc)
        finally:
            heartbeat.cancel()

    async def _process(self, job: LessonAsset) -> AssetStatus:
        if job.transcript_at is None:
            await self._transcribe(job)
        async with self._p.sessions() as session:
            segments = await transcripts.list_segments(session, key_of(job))
        if not segments:
            return AssetStatus.NO_AUDIO
        stale_index = (
            job.indexed_at is None
            or job.index_version != INDEX_VERSION
            or job.embedding_model != self._p.embedder.model_name
        )
        if stale_index:
            await self._index(job, segments)
        return AssetStatus.READY

    async def _transcribe(self, job: LessonAsset) -> None:
        prompt = build_prompt(await self._current_lesson(job))
        workdir = self._p.work_dir / f"{job.video_id}-{uuid4().hex[:8]}"
        try:
            try:
                audio = await self._p.audio.load(
                    job.hls_master_path or f"{job.video_id}/master.m3u8", workdir
                )
            except NoAudio:
                segments: list[Segment] = []
            else:
                segments = await self._off_loop(self._p.transcriber.transcribe, audio, prompt)
        finally:
            await asyncio.to_thread(functools.partial(shutil.rmtree, workdir, ignore_errors=True))
        segments = clamp_to_duration(segments, job.duration_ms)
        async with self._p.sessions.begin() as session:
            if not await assets.lock_if_held(session, job):
                raise Superseded
            await transcripts.replace_segments(session, key_of(job), segments)
            await assets.stamp_transcript(session, job)

    async def _index(self, job: LessonAsset, segments: list[Segment]) -> None:
        chunks = chunk_segments(segments)
        vectors = await self._off_loop(self._p.embedder.embed_documents, [chunk.text for chunk in chunks])
        async with self._p.sessions.begin() as session:
            if not await assets.lock_if_held(session, job):
                raise Superseded
            await transcripts.replace_chunks(session, key_of(job), job.course_id, chunks, vectors)
            await assets.stamp_index(session, job, INDEX_VERSION, self._p.embedder.model_name)

    async def _current_lesson(self, job: LessonAsset) -> CatalogueLesson | None:
        """The lesson as the catalogue has it now, for the prompt. A newer version is queued instead of
        transcribing an old one; the catalogue being down only costs the prompt."""
        try:
            lesson = await self._p.catalogue.get_lesson(job.video_id)
        except CatalogueUnavailable as exc:
            log.warning("Catalogue unavailable (%s); transcribing %s without its titles", exc, job.video_id)
            return None
        version = None if lesson is None else version_of(job.tenant_id, lesson)
        if version is None:
            raise LessonGone
        if version.source_version > job.source_version:
            async with self._p.sessions.begin() as session:
                await assets.enqueue_version(session, version)
            raise Superseded
        return lesson

    async def _fail(self, job: LessonAsset, code: AssetErrorCode, exc: Exception) -> None:
        """A permanent failure: retrying cannot help until the lesson is rebuilt."""
        message = _message(exc)
        log.warning("%s failed: %s", job.video_id, message)
        await self._settle(lambda s: assets.fail(s, job, code, message))

    async def _retry_or_give_up(self, job: LessonAsset, exc: Exception) -> None:
        message = _message(exc)
        if job.attempts >= MAX_ATTEMPTS:
            log.error("%s failed %d times; giving up: %s", job.video_id, job.attempts, message, exc_info=exc)
            await self._settle(lambda s: assets.fail(s, job, AssetErrorCode.GAVE_UP, message))
            return
        delay = RETRY_DELAYS[job.attempts - 1]
        log.warning("%s failed (%s); retrying in %s", job.video_id, message, delay, exc_info=exc)
        await self._settle(lambda s: assets.retry_later(s, job, delay, message))

    async def _keep_lease(self, job: LessonAsset) -> None:
        interval = self._p.lease.total_seconds() / 3
        while True:
            await asyncio.sleep(interval)
            try:
                async with self._p.sessions.begin() as session:
                    held = await assets.renew_lease(session, job, self._p.lease)
            except (SQLAlchemyError, OSError) as exc:
                log.warning("Could not renew the lease on %s (%s)", job.video_id, exc)
                continue
            if not held:
                log.info("%s changed while it was processed; no longer renewing its lease", job.video_id)
                return

    async def _settle(self, write: Callable[[AsyncSession], Awaitable[object]]) -> None:
        """Record a job's outcome. If Postgres is down the lease runs out and the job is claimed again."""
        try:
            async with self._p.sessions.begin() as session:
                await write(session)
        except (SQLAlchemyError, OSError) as exc:
            log.error("Could not record a job's outcome (%s); it will be retried after its lease", exc)

    async def _off_loop[T](self, fn: Callable[..., T], *args: object) -> T:
        """CPU-bound model work runs on the worker's own threads, so Kafka and leases keep moving."""
        return await asyncio.get_running_loop().run_in_executor(
            self._p.executor, functools.partial(fn, *args)
        )
