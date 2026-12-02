"""ai-worker: the work-dir sweep, and how main() tells a clean stop from a part that failed."""

import asyncio
import logging
import os
import shutil
import signal
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from ai_service import worker_main
from ai_service.config import Settings
from ai_service.worker_main import WORK_DIR_MAX_AGE_SECONDS, sweep_work_dir
from tests.factories import make_settings

NOW = 1_800_000_000.0
MAX_AGE = 3600.0


def aged(path: Path, seconds: float) -> Path:
    os.utime(path, (NOW - seconds, NOW - seconds))
    return path


def job_dir(work_dir: Path, name: str, age: float) -> Path:
    path = work_dir / name
    path.mkdir()
    (path / "segment_00000.ts").write_bytes(b"ts")
    return aged(path, age)


def stray_file(work_dir: Path, name: str, age: float) -> Path:
    path = work_dir / name
    path.write_bytes(b"ts")
    return aged(path, age)


def test_the_sweep_removes_only_what_is_older_than_the_max_age(tmp_path: Path) -> None:
    job_dir(tmp_path, "vid-1-crashed", MAX_AGE + 1)
    stray_file(tmp_path, "joined.ts", MAX_AGE * 2)
    job_dir(tmp_path, "vid-2-running", 60)
    job_dir(tmp_path, "vid-3-exactly-an-hour", MAX_AGE)

    assert sweep_work_dir(tmp_path, MAX_AGE, NOW) == 2
    assert sorted(entry.name for entry in tmp_path.iterdir()) == ["vid-2-running", "vid-3-exactly-an-hour"]


def test_a_missing_work_dir_is_nothing_to_sweep(tmp_path: Path) -> None:
    assert sweep_work_dir(tmp_path / "missing", MAX_AGE, NOW) == 0


def test_an_entry_that_cannot_be_removed_is_logged_and_skipped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    job_dir(tmp_path, "vid-1-stuck", MAX_AGE + 1)
    job_dir(tmp_path, "vid-2-crashed", MAX_AGE + 1)
    real_rmtree = shutil.rmtree

    def rmtree(path: str | os.PathLike[str]) -> None:
        if Path(path).name == "vid-1-stuck":
            raise PermissionError(path)
        real_rmtree(path)

    monkeypatch.setattr(shutil, "rmtree", rmtree)
    with caplog.at_level(logging.WARNING, logger="ai_service.worker"):
        assert sweep_work_dir(tmp_path, MAX_AGE, NOW) == 1
    assert [entry.name for entry in tmp_path.iterdir()] == ["vid-1-stuck"]
    assert "vid-1-stuck" in caplog.text


BOOM = "the job runner fell over"
Behaviour = Callable[[asyncio.Event], Awaitable[None]]


async def until_stopped(stop: asyncio.Event) -> None:
    await stop.wait()


async def returns_at_once(stop: asyncio.Event) -> None:
    return None


async def raises_at_once(stop: asyncio.Event) -> None:
    raise RuntimeError(BOOM)


async def raises_when_stopped(stop: asyncio.Event) -> None:
    await stop.wait()
    raise RuntimeError(BOOM)


@asynccontextmanager
async def no_s3(settings: Settings) -> AsyncIterator[object]:
    yield object()


class Worker:
    """main() with its long-running parts played by the test; signal handlers are recorded, not installed."""

    PARTS = frozenset({"consumer", "reconcile", "jobs-0", "jobs-1"})

    def __init__(self, monkeypatch: pytest.MonkeyPatch, behaviours: dict[str, Behaviour]) -> None:
        self.handlers: dict[int, Callable[[], object]] = {}
        self.running: set[str] = set()
        self.all_running = asyncio.Event()
        self._behaviours = behaviours
        worker = self

        class Consumer:
            def __init__(self, *_: object) -> None:
                pass

            async def run(self, stop: asyncio.Event) -> None:
                await worker.play("consumer", stop)

        class Runner:
            def __init__(self, pipeline: object, owner: str, wake: asyncio.Event) -> None:
                self.name = f"jobs-{owner.rsplit('/', 1)[1]}"

            async def run(self, stop: asyncio.Event) -> None:
                await worker.play(self.name, stop)

        async def reconcile_loop(stop: asyncio.Event, wake: asyncio.Event, **_: object) -> None:
            await worker.play("reconcile", stop)

        def add_signal_handler(sig: int, callback: Callable[[], object]) -> None:
            worker.handlers[sig] = callback

        monkeypatch.setattr(asyncio.get_running_loop(), "add_signal_handler", add_signal_handler)
        monkeypatch.setattr(worker_main, "s3_client", no_s3)
        monkeypatch.setattr(worker_main, "LifecycleConsumer", Consumer)
        monkeypatch.setattr(worker_main, "JobRunner", Runner)
        monkeypatch.setattr(worker_main, "reconcile_loop", reconcile_loop)

    async def play(self, name: str, stop: asyncio.Event) -> None:
        self.running.add(name)
        if self.running == self.PARTS:
            self.all_running.set()
        await self._behaviours.get(name, until_stopped)(stop)

    async def main(self, settings: Settings, *, sigterm: bool) -> int:
        task = asyncio.create_task(worker_main.main(settings))
        async with asyncio.timeout(5):
            if sigterm:
                await self.all_running.wait()
                self.handlers[signal.SIGTERM]()
            return await task


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return make_settings(ai_work_dir=tmp_path / "work", ai_worker_concurrency=2)


def errors(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [record.getMessage() for record in caplog.records if record.levelno >= logging.ERROR]


async def test_a_clean_sigterm_stops_every_part_and_exits_0(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, settings: Settings
) -> None:
    worker = Worker(monkeypatch, {})
    with caplog.at_level(logging.INFO, logger="ai_service.worker"):
        assert await worker.main(settings, sigterm=True) == 0
    assert set(worker.handlers) == {signal.SIGINT, signal.SIGTERM}
    assert worker.running == Worker.PARTS
    assert errors(caplog) == []
    assert "ai-worker stopped" in caplog.text


@pytest.mark.parametrize(
    ("part", "behaviour", "sigterm"),
    [
        ("consumer", returns_at_once, False),
        ("reconcile", raises_at_once, False),
        ("jobs-1", raises_when_stopped, True),
    ],
    ids=["ended-before-stop", "raised-before-stop", "raised-while-stopping"],
)
async def test_a_part_that_failed_or_ended_early_makes_the_worker_exit_1(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    settings: Settings,
    part: str,
    behaviour: Behaviour,
    sigterm: bool,
) -> None:
    worker = Worker(monkeypatch, {part: behaviour})
    with caplog.at_level(logging.INFO, logger="ai_service.worker"):
        assert await worker.main(settings, sigterm=sigterm) == 1
    assert errors(caplog) == [f"{part} stopped unexpectedly"]
    assert (BOOM in caplog.text) is (behaviour is not returns_at_once)
    assert "ai-worker stopped" in caplog.text


@pytest.fixture
def leftover(settings: Settings) -> Path:
    path = settings.ai_work_dir / "vid-9-crashed"
    path.mkdir(parents=True)
    then = time.time() - 2 * WORK_DIR_MAX_AGE_SECONDS
    os.utime(path, (then, then))
    return path


async def test_the_work_dir_is_made_and_swept_off_the_event_loop(
    monkeypatch: pytest.MonkeyPatch, settings: Settings, leftover: Path
) -> None:
    loop_thread = threading.current_thread()
    on_loop: dict[str, bool] = {}
    real_mkdir, real_sweep = Path.mkdir, worker_main.sweep_work_dir

    def mkdir(path: Path, mode: int = 0o777, parents: bool = False, exist_ok: bool = False) -> None:
        if path == settings.ai_work_dir:
            on_loop["mkdir"] = threading.current_thread() is loop_thread
        real_mkdir(path, mode, parents, exist_ok)

    def sweep(work_dir: Path, max_age_seconds: float, now: float) -> int:
        on_loop["sweep"] = threading.current_thread() is loop_thread
        return real_sweep(work_dir, max_age_seconds, now)

    monkeypatch.setattr(Path, "mkdir", mkdir)
    monkeypatch.setattr(worker_main, "sweep_work_dir", sweep)
    assert await Worker(monkeypatch, {}).main(settings, sigterm=True) == 0
    assert on_loop == {"mkdir": False, "sweep": False}
    assert not await asyncio.to_thread(leftover.exists)
