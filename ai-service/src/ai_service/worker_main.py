"""The `ai-worker` process: the `video.lifecycle` consumer, the job runner and reconcile."""

import asyncio
import logging
import os
import shutil
import signal
import socket
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path

from sqlalchemy.exc import SQLAlchemyError

from ai_service import __version__
from ai_service.catalogue.client import Catalogue, CatalogueClient, CatalogueUnavailable
from ai_service.config import Settings, get_settings
from ai_service.db.engine import SessionFactory, engine_from_settings, session_factory
from ai_service.ingest.audio import AudioSource
from ai_service.ingest.consumer import LifecycleConsumer
from ai_service.ingest.embed import FastEmbedEmbedder
from ai_service.ingest.jobs import JobRunner, Pipeline
from ai_service.ingest.reconcile import reconcile
from ai_service.ingest.storage import s3_client
from ai_service.ingest.transcribe import WhisperTranscriber
from ai_service.log import setup_logging
from ai_service.waits import sleep_or_stop

log = logging.getLogger("ai_service.worker")

MODEL_THREAD_PREFIX = "ai-model"
WORK_DIR_MAX_AGE_SECONDS = 3600
RECONCILE_RETRY_SECONDS = 60.0


def sweep_work_dir(work_dir: Path, max_age_seconds: float, now: float) -> int:
    """Remove what a crashed run left in the work dir (the transcoder's pattern)."""
    removed = 0
    if not work_dir.is_dir():
        return removed
    for entry in work_dir.iterdir():
        try:
            if now - entry.stat().st_mtime <= max_age_seconds:
                continue
            if entry.is_dir():
                shutil.rmtree(entry)
            else:
                entry.unlink()
            removed += 1
        except OSError:
            log.warning("Could not remove %s", entry)
    return removed


async def reconcile_loop(
    stop: asyncio.Event,
    wake: asyncio.Event,
    *,
    sessions: SessionFactory,
    catalogue: Catalogue,
    settings: Settings,
) -> None:
    interval = settings.ai_reconcile_interval_minutes * 60.0
    while not stop.is_set():
        delay = interval
        try:
            result = await reconcile(
                sessions=sessions,
                catalogue=catalogue,
                tenant_id=settings.default_tenant,
                embedding_model=settings.ai_embed_model,
            )
        except (CatalogueUnavailable, SQLAlchemyError, OSError) as exc:
            log.warning("Reconcile failed (%s); retrying in %.0fs", exc, RECONCILE_RETRY_SECONDS)
            delay = RECONCILE_RETRY_SECONDS
        else:
            log.info(
                "Reconcile: %d READY lessons, %d queued, %d to re-index, %d removed",
                result.scanned,
                result.queued,
                result.reindexed,
                result.removed,
            )
            if result.queued or result.reindexed:
                wake.set()
        if await sleep_or_stop(stop, delay):
            return


async def main(settings: Settings) -> int:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)

    await asyncio.to_thread(settings.ai_work_dir.mkdir, parents=True, exist_ok=True)
    swept = await asyncio.to_thread(
        sweep_work_dir, settings.ai_work_dir, WORK_DIR_MAX_AGE_SECONDS, time.time()
    )
    if swept:
        log.info("Removed %d leftover work dirs", swept)

    engine = engine_from_settings(settings)
    sessions = session_factory(engine)
    catalogue = CatalogueClient.from_settings(settings)
    executor = ThreadPoolExecutor(settings.ai_worker_concurrency, thread_name_prefix=MODEL_THREAD_PREFIX)
    wake = asyncio.Event()
    owner = f"{socket.gethostname()}:{os.getpid()}"
    failed = False
    try:
        async with s3_client(settings) as s3:
            pipeline = Pipeline(
                sessions=sessions,
                catalogue=catalogue,
                audio=AudioSource(s3, settings.s3_processed_video_bucket),
                transcriber=WhisperTranscriber(
                    settings.ai_whisper_model,
                    settings.ai_whisper_compute_type,
                    settings.ai_model_cache_dir,
                    workers=settings.ai_worker_concurrency,
                ),
                embedder=FastEmbedEmbedder(
                    settings.ai_embed_model, settings.ai_embed_dim, settings.ai_model_cache_dir
                ),
                executor=executor,
                work_dir=settings.ai_work_dir,
                lease=timedelta(minutes=settings.ai_worker_lease_minutes),
            )
            tasks = {
                asyncio.create_task(
                    LifecycleConsumer(settings, sessions, wake.set).run(stop), name="consumer"
                ),
                asyncio.create_task(
                    reconcile_loop(stop, wake, sessions=sessions, catalogue=catalogue, settings=settings),
                    name="reconcile",
                ),
            }
            for index in range(settings.ai_worker_concurrency):
                runner = JobRunner(pipeline, f"{owner}/{index}", wake)
                tasks.add(asyncio.create_task(runner.run(stop), name=f"jobs-{index}"))
            log.info("ai-worker %s started (%d job runner(s))", __version__, settings.ai_worker_concurrency)

            stopping = asyncio.create_task(stop.wait())
            done, _ = await asyncio.wait({*tasks, stopping}, return_when=asyncio.FIRST_COMPLETED)
            for task in done - {stopping}:
                error = None if task.cancelled() else task.exception()
                if stop.is_set() and error is None:
                    continue  # it saw the stop signal before this loop did
                failed = True
                log.error("%s stopped unexpectedly", task.get_name(), exc_info=error)
            stop.set()
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, stopping, return_exceptions=True)
    finally:
        executor.shutdown(wait=False, cancel_futures=True)
        await catalogue.aclose()
        await engine.dispose()
    log.info("ai-worker stopped")
    return 1 if failed else 0


def run() -> None:
    settings = get_settings()
    setup_logging(settings.log_level)
    code = asyncio.run(main(settings))
    if any(t.name.startswith(MODEL_THREAD_PREFIX) and t.is_alive() for t in threading.enumerate()):
        # A transcription cannot be interrupted; its lesson was already handed back to the queue.
        log.info("Not waiting for the transcription in progress")
        logging.shutdown()
        os._exit(code)
    sys.exit(code)
