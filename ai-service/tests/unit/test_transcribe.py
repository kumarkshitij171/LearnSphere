"""Whisper's prompt, and WhisperTranscriber over a stand-in model (no model is downloaded)."""

from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Self

import numpy as np
import pytest

from ai_service.ingest import transcribe
from ai_service.ingest.transcribe import PROMPT_MAX_CHARS, WhisperTranscriber, build_prompt
from ai_service.ingest.types import Segment
from tests.unit.fakes import make_course, make_lesson

SILENCE = np.zeros(16_000, dtype=np.float32)


class FakeWhisper:
    """Stands in for faster_whisper.WhisperModel: built like it, and hears what the test says."""

    def __init__(self, *heard: tuple[float, float, str, float]) -> None:
        self.heard = [SimpleNamespace(start=s, end=e, text=t, avg_logprob=p) for s, e, t, p in heard]
        self.built: list[dict[str, object]] = []
        self.asked: list[dict[str, object]] = []

    def __call__(self, name: str, **options: object) -> Self:
        self.built.append({"name": name, **options})
        return self

    def transcribe(self, audio: object, **options: object) -> tuple[Iterator[SimpleNamespace], None]:
        self.asked.append(options)
        return iter(self.heard), None


def install(monkeypatch: pytest.MonkeyPatch, whisper: FakeWhisper) -> FakeWhisper:
    monkeypatch.setattr(transcribe, "WhisperModel", whisper)
    return whisper


def test_no_lesson_gives_no_prompt() -> None:
    assert build_prompt(None) is None


def test_the_prompt_joins_the_course_title_lesson_title_and_description() -> None:
    lesson = make_lesson(title="Ownership", description="Moves, borrows and lifetimes")
    assert build_prompt(lesson) == "Rust for Beginners. Ownership. Moves, borrows and lifetimes"


def test_a_lesson_without_a_course_is_prompted_by_its_own_text() -> None:
    assert build_prompt(make_lesson(course=None, description=None)) == "Ownership"


def test_blank_parts_are_left_out_and_the_rest_trimmed() -> None:
    lesson = make_lesson(course=make_course(title="  "), title="  Ownership  ", description=" \n ")
    assert build_prompt(lesson) == "Ownership"


def test_the_prompt_is_capped_at_400_characters() -> None:
    prompt = build_prompt(make_lesson(description="borrow " * 200))
    assert prompt is not None
    assert len(prompt) == PROMPT_MAX_CHARS
    assert prompt.startswith("Rust for Beginners. Ownership. borrow borrow")


def test_a_lesson_with_nothing_to_say_gives_no_prompt() -> None:
    assert build_prompt(make_lesson(course=None, title="   ", description=None)) is None


def test_whisper_segments_become_trimmed_millisecond_segments_with_a_confidence(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    install(
        monkeypatch,
        FakeWhisper(
            (0.0, 2.5, " Hello there. ", -0.1),
            (2.5, 2.6, "   ", -1.0),
            (3.0004, 4.2, "General Kenobi", -0.5),
        ),
    )
    assert WhisperTranscriber("small.en", "int8", tmp_path).transcribe(SILENCE, None) == [
        Segment(0, 2_500, "Hello there.", 0.9048),
        Segment(3_000, 4_200, "General Kenobi", 0.6065),
    ]


def test_whisper_times_never_go_below_zero_or_backwards(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    install(monkeypatch, FakeWhisper((-0.2, -0.1, "early", -0.2), (5.0, 4.9, "backwards", -0.3)))
    assert WhisperTranscriber("small.en", "int8", tmp_path).transcribe(SILENCE, None) == [
        Segment(0, 0, "early", 0.8187),
        Segment(5_000, 5_000, "backwards", 0.7408),
    ]


def test_whisper_is_asked_for_english_with_vad_and_the_prompt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    whisper = install(monkeypatch, FakeWhisper())
    WhisperTranscriber("small.en", "int8", tmp_path).transcribe(SILENCE, "Rust for Beginners. Ownership")
    (options,) = whisper.asked
    assert options["language"] == "en"
    assert options["vad_filter"] is True
    assert options["initial_prompt"] == "Rust for Beginners. Ownership"


def test_the_whisper_model_loads_once_on_first_use(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    whisper = install(monkeypatch, FakeWhisper())
    transcriber = WhisperTranscriber("small.en", "int8", tmp_path)
    assert whisper.built == []
    transcriber.transcribe(SILENCE, None)
    transcriber.transcribe(SILENCE, None)
    assert whisper.built == [
        {
            "name": "small.en",
            "device": "cpu",
            "compute_type": "int8",
            "download_root": str(tmp_path / "whisper"),
            "num_workers": 1,
        }
    ]


@pytest.mark.parametrize("workers", [1, 4, 8])
def test_the_whisper_model_gets_a_worker_for_each_runner(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, workers: int
) -> None:
    whisper = install(monkeypatch, FakeWhisper())
    WhisperTranscriber("small.en", "int8", tmp_path, workers=workers).transcribe(SILENCE, None)
    (built,) = whisper.built
    assert built["num_workers"] == workers
