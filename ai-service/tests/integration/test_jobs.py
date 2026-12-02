"""The job runner (SYSTEM_DESIGN.md §7.1, §16): stages, outcomes and versions; fake models, a real pool."""

import asyncio
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from sqlalchemy import func, select

from ai_service.db.engine import SessionFactory
from ai_service.db.models import AssetErrorCode, AssetStatus, LessonChunk
from ai_service.db.repos import assets, transcripts
from ai_service.db.repos.assets import LessonVersion
from ai_service.ingest.audio import CorruptMedia, NoAudio, SourceMissing
from ai_service.ingest.chunk import INDEX_VERSION, chunk_segments
from ai_service.ingest.jobs import MAX_ATTEMPTS, RETRY_DELAYS, JobRunner, Pipeline
from ai_service.ingest.types import Segment
from tests.integration.fakes import FakeAudio, FakeCatalogue, FakeEmbedder, FakeTranscriber
from tests.integration.support import (
    EMBED_MODEL,
    LEASE,
    LESSON,
    OWNER,
    SEGMENTS,
    TENANT,
    V1,
    V2,
    catalogue_lesson,
    claim,
    derived_counts,
    enqueue,
    fetch,
    ready,
    scalar,
    set_columns,
    version,
)

pytestmark = pytest.mark.integration

CHUNK_TEXTS = [chunk.text for chunk in chunk_segments(SEGMENTS)]


@pytest.fixture
def executor() -> Iterator[ThreadPoolExecutor]:
    pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="test-model")
    yield pool
    pool.shutdown(wait=True)


@pytest.fixture
def audio() -> FakeAudio:
    return FakeAudio()


@pytest.fixture
def transcriber() -> FakeTranscriber:
    return FakeTranscriber(SEGMENTS)


@pytest.fixture
def embedder() -> FakeEmbedder:
    return FakeEmbedder(EMBED_MODEL)


@pytest.fixture
def pipeline(
    sessions: SessionFactory,
    catalogue: FakeCatalogue,
    audio: FakeAudio,
    transcriber: FakeTranscriber,
    embedder: FakeEmbedder,
    executor: ThreadPoolExecutor,
    tmp_path: Path,
) -> Pipeline:
    return Pipeline(
        sessions=sessions,
        catalogue=catalogue,
        audio=audio,
        transcriber=transcriber,
        embedder=embedder,
        executor=executor,
        work_dir=tmp_path,
        lease=LEASE,
    )


@pytest.fixture
async def queued(sessions: SessionFactory, catalogue: FakeCatalogue) -> LessonVersion:
    """Version V1 queued, and READY at V1 in the catalogue."""
    catalogue.add(catalogue_lesson())
    lesson = version()
    await enqueue(sessions, lesson)
    return lesson


async def run_next(sessions: SessionFactory, pipeline: Pipeline) -> None:
    job = await claim(sessions)
    assert job is not None
    await JobRunner(pipeline, OWNER, asyncio.Event()).run_job(job)


async def chunk_rows(sessions: SessionFactory) -> list[tuple[str, int]]:
    rows = await scalar(
        sessions,
        "SELECT array_agg(text || '|' || ai.vector_dims(embedding) ORDER BY seq) FROM ai.lesson_chunks",
    )
    return [] if rows is None else [(row.rsplit("|", 1)[0], int(row.rsplit("|", 1)[1])) for row in rows]


async def passages(sessions: SessionFactory) -> list[tuple[int, int, int]]:
    """Each stored search passage as (seq, start_ms, end_ms)."""
    stmt = select(LessonChunk.seq, LessonChunk.start_ms, LessonChunk.end_ms).order_by(LessonChunk.seq)
    async with sessions() as session:
        return [(seq, start_ms, end_ms) for seq, start_ms, end_ms in await session.execute(stmt)]


def spoken(word: str, count: int) -> str:
    return " ".join([word] * count)


async def test_a_lesson_with_speech_ends_ready_with_its_transcript_and_index(
    sessions: SessionFactory,
    pipeline: Pipeline,
    queued: LessonVersion,
    audio: FakeAudio,
    transcriber: FakeTranscriber,
    embedder: FakeEmbedder,
) -> None:
    await run_next(sessions, pipeline)

    row = await fetch(sessions)
    assert row.status == AssetStatus.READY
    assert row.transcript_at is not None
    assert row.indexed_at is not None
    assert (row.index_version, row.embedding_model) == (INDEX_VERSION, EMBED_MODEL)
    assert (row.lease_owner, row.lease_until, row.error_code, row.error_message) == (None, None, None, None)
    async with sessions() as session:
        assert await transcripts.list_segments(session, queued.key) == list(SEGMENTS)
    assert await chunk_rows(sessions) == [(text, 384) for text in CHUNK_TEXTS]
    assert audio.keys == [f"{LESSON}/master.m3u8"]
    # Whisper is primed with the course title, the lesson title and its description.
    assert transcriber.prompts == [f"Linear Algebra. Title of {LESSON}. What an eigenvector is"]
    assert embedder.batches == [CHUNK_TEXTS]


async def test_passages_share_a_segment_only_when_the_next_one_grows_past_it(
    sessions: SessionFactory,
    pipeline: Pipeline,
    queued: LessonVersion,
    transcriber: FakeTranscriber,
    embedder: FakeEmbedder,
) -> None:
    # 160 words close the first passage and "two" opens the second; "three" cannot take in 230 more
    # words, so the third passage starts after it instead of repeating it alone.
    transcriber.segments = [
        Segment(0, 8_000, spoken("one", 100)),
        Segment(8_000, 16_000, spoken("two", 60)),
        Segment(16_000, 24_000, spoken("three", 30)),
        Segment(24_000, 32_000, spoken("four", 230)),
    ]

    await run_next(sessions, pipeline)

    assert (await fetch(sessions)).status == AssetStatus.READY
    assert await passages(sessions) == [(1, 0, 16_000), (2, 8_000, 24_000), (3, 24_000, 32_000)]
    assert [len(batch) for batch in embedder.batches] == [3]


async def test_a_lesson_without_audio_ends_no_audio(
    sessions: SessionFactory,
    pipeline: Pipeline,
    queued: LessonVersion,
    audio: FakeAudio,
    transcriber: FakeTranscriber,
    embedder: FakeEmbedder,
) -> None:
    audio.error = NoAudio()

    await run_next(sessions, pipeline)

    row = await fetch(sessions)
    assert (row.status, row.error_code, row.lease_owner) == (AssetStatus.NO_AUDIO, None, None)
    assert row.transcript_at is not None
    assert await derived_counts(sessions, queued.key) == (0, 0)
    assert transcriber.prompts == []
    assert embedder.batches == []


@pytest.mark.parametrize(
    ("error", "code"),
    [(SourceMissing, AssetErrorCode.SOURCE_MISSING), (CorruptMedia, AssetErrorCode.CORRUPT_MEDIA)],
    ids=["source-missing", "corrupt-media"],
)
async def test_a_permanent_media_error_fails_at_once(
    sessions: SessionFactory,
    pipeline: Pipeline,
    queued: LessonVersion,
    audio: FakeAudio,
    error: type[Exception],
    code: AssetErrorCode,
) -> None:
    audio.error = error("s3://processed-video/lesson-1/master.m3u8 is unusable")

    await run_next(sessions, pipeline)

    row = await fetch(sessions)
    assert (row.status, row.error_code, row.attempts, row.next_attempt_at, row.lease_owner) == (
        AssetStatus.FAILED,
        code,
        1,
        None,
        None,
    )
    assert row.error_message == f"{error.__name__}: s3://processed-video/lesson-1/master.m3u8 is unusable"
    assert await claim(sessions) is None


@pytest.mark.parametrize("attempts_before", [0, 1, 2])
async def test_a_transient_error_backs_off_and_waits_its_turn(
    sessions: SessionFactory,
    pipeline: Pipeline,
    queued: LessonVersion,
    transcriber: FakeTranscriber,
    attempts_before: int,
) -> None:
    await set_columns(sessions, attempts=attempts_before)
    transcriber.error = RuntimeError("the model ran out of memory")

    await run_next(sessions, pipeline)

    row = await fetch(sessions)
    assert (row.status, row.attempts, row.error_code, row.lease_owner) == (
        AssetStatus.PENDING,
        attempts_before + 1,
        None,
        None,
    )
    assert row.error_message == "RuntimeError: the model ran out of memory"
    assert row.next_attempt_at is not None
    assert row.next_attempt_at - row.updated_at == RETRY_DELAYS[attempts_before]
    assert await derived_counts(sessions, queued.key) == (0, 0)
    assert await claim(sessions) is None


async def test_the_last_attempt_gives_up(
    sessions: SessionFactory, pipeline: Pipeline, queued: LessonVersion, transcriber: FakeTranscriber
) -> None:
    await set_columns(sessions, attempts=MAX_ATTEMPTS - 1)
    transcriber.error = RuntimeError("still broken")

    await run_next(sessions, pipeline)

    row = await fetch(sessions)
    assert (row.status, row.error_code, row.error_message, row.attempts) == (
        AssetStatus.FAILED,
        AssetErrorCode.GAVE_UP,
        "RuntimeError: still broken",
        MAX_ATTEMPTS,
    )


async def test_a_job_its_workers_kept_dying_on_gives_up_without_running(
    sessions: SessionFactory,
    pipeline: Pipeline,
    queued: LessonVersion,
    catalogue: FakeCatalogue,
    audio: FakeAudio,
) -> None:
    await set_columns(sessions, attempts=MAX_ATTEMPTS)

    await run_next(sessions, pipeline)

    row = await fetch(sessions)
    assert (row.status, row.error_code, row.attempts) == (
        AssetStatus.FAILED,
        AssetErrorCode.GAVE_UP,
        MAX_ATTEMPTS + 1,
    )
    assert (catalogue.lookups, audio.keys) == ([], [])


async def test_a_newer_version_in_the_catalogue_is_queued_instead(
    sessions: SessionFactory,
    pipeline: Pipeline,
    queued: LessonVersion,
    catalogue: FakeCatalogue,
    audio: FakeAudio,
) -> None:
    catalogue.add(catalogue_lesson(ready_at=V2))

    await run_next(sessions, pipeline)

    row = await fetch(sessions)
    assert (row.status, row.source_version, row.attempts, row.lease_owner, row.transcript_at) == (
        AssetStatus.PENDING,
        V2,
        0,
        None,
        None,
    )
    assert audio.keys == []
    assert await derived_counts(sessions, queued.key) == (0, 0)


@pytest.mark.parametrize("in_catalogue", ["gone", "not-ready"])
async def test_a_lesson_the_catalogue_no_longer_has_ready_is_removed(
    sessions: SessionFactory,
    pipeline: Pipeline,
    queued: LessonVersion,
    catalogue: FakeCatalogue,
    audio: FakeAudio,
    in_catalogue: str,
) -> None:
    if in_catalogue == "gone":
        catalogue.lessons.clear()
    else:
        catalogue.add(catalogue_lesson(status="TRANSCODING", ready_at=None))

    await run_next(sessions, pipeline)

    row = await fetch(sessions)
    assert (row.status, row.lease_owner, row.queued_at) == (AssetStatus.REMOVED, None, None)
    assert audio.keys == []


async def test_the_catalogue_being_down_costs_only_the_prompt(
    sessions: SessionFactory,
    pipeline: Pipeline,
    queued: LessonVersion,
    catalogue: FakeCatalogue,
    transcriber: FakeTranscriber,
) -> None:
    catalogue.down = True

    await run_next(sessions, pipeline)

    assert (await fetch(sessions)).status == AssetStatus.READY
    assert transcriber.prompts == [None]


async def test_a_resumed_job_with_a_transcript_only_indexes(
    sessions: SessionFactory,
    pipeline: Pipeline,
    queued: LessonVersion,
    catalogue: FakeCatalogue,
    audio: FakeAudio,
    transcriber: FakeTranscriber,
    embedder: FakeEmbedder,
) -> None:
    async with sessions.begin() as session:
        await transcripts.replace_segments(session, queued.key, SEGMENTS)
    await set_columns(sessions, transcript_at=func.now())

    await run_next(sessions, pipeline)

    row = await fetch(sessions)
    assert (row.status, row.index_version) == (AssetStatus.READY, INDEX_VERSION)
    assert (catalogue.lookups, audio.keys, transcriber.prompts) == ([], [], [])
    assert embedder.batches == [CHUNK_TEXTS]
    assert await derived_counts(sessions, queued.key) == (len(SEGMENTS), len(CHUNK_TEXTS))


async def test_a_stale_index_is_rebuilt_without_transcribing_again(
    sessions: SessionFactory,
    pipeline: Pipeline,
    audio: FakeAudio,
    transcriber: FakeTranscriber,
    embedder: FakeEmbedder,
) -> None:
    lesson = await ready(sessions, index_version=INDEX_VERSION - 1)
    async with sessions.begin() as session:
        assert await assets.requeue_stale_index(session, TENANT, INDEX_VERSION, EMBED_MODEL) == 1

    await run_next(sessions, pipeline)

    row = await fetch(sessions)
    assert (row.status, row.index_version, row.embedding_model) == (
        AssetStatus.READY,
        INDEX_VERSION,
        EMBED_MODEL,
    )
    assert (audio.keys, transcriber.prompts) == ([], [])
    assert embedder.batches == [CHUNK_TEXTS]
    assert await chunk_rows(sessions) == [(text, 384) for text in CHUNK_TEXTS]
    assert await derived_counts(sessions, lesson.key) == (len(SEGMENTS), len(CHUNK_TEXTS))


async def test_a_job_with_a_current_index_is_only_settled(
    sessions: SessionFactory, pipeline: Pipeline, transcriber: FakeTranscriber, embedder: FakeEmbedder
) -> None:
    # A worker that died after INDEX but before it settled the row.
    await ready(sessions)
    await set_columns(sessions, status=AssetStatus.PENDING)

    await run_next(sessions, pipeline)

    assert (await fetch(sessions)).status == AssetStatus.READY
    assert (transcriber.prompts, embedder.batches) == ([], [])


@pytest.mark.parametrize("change", ["newer-version", "removal"])
async def test_a_change_while_the_job_runs_drops_its_writes(
    sessions: SessionFactory, pipeline: Pipeline, queued: LessonVersion, audio: FakeAudio, change: str
) -> None:
    async def newer_version() -> None:
        await enqueue(sessions, version(at=V2))

    async def removal() -> None:
        async with sessions.begin() as session:
            await assets.remove_if_not_newer(session, queued.key, V1)

    audio.during_load = newer_version if change == "newer-version" else removal

    await run_next(sessions, pipeline)

    row = await fetch(sessions)
    expected = (AssetStatus.PENDING, V2) if change == "newer-version" else (AssetStatus.REMOVED, V1)
    assert (row.status, row.source_version) == expected
    assert (row.transcript_at, row.lease_owner) == (None, None)
    assert await derived_counts(sessions, queued.key) == (0, 0)


async def test_a_cancelled_job_is_handed_back_without_counting_the_attempt(
    sessions: SessionFactory, pipeline: Pipeline, queued: LessonVersion, audio: FakeAudio
) -> None:
    audio.hold = asyncio.Event()
    job = await claim(sessions)
    assert job is not None

    task = asyncio.create_task(JobRunner(pipeline, OWNER, asyncio.Event()).run_job(job))
    await asyncio.wait_for(audio.loading.wait(), timeout=10)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    row = await fetch(sessions)
    assert (row.status, row.attempts, row.lease_owner, row.lease_until) == (
        AssetStatus.PENDING,
        0,
        None,
        None,
    )
