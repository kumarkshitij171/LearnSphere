import logging
import math
import threading
from pathlib import Path
from typing import Any, Protocol

from faster_whisper import WhisperModel

from ai_service.catalogue.schemas import CatalogueLesson
from ai_service.ingest.audio import Audio
from ai_service.ingest.types import Segment

log = logging.getLogger(__name__)

LANGUAGE = "en"
PROMPT_MAX_CHARS = 400


class Transcriber(Protocol):
    def transcribe(self, audio: Audio, prompt: str | None) -> list[Segment]: ...


def build_prompt(lesson: CatalogueLesson | None) -> str | None:
    """Course and lesson titles prime Whisper, so the course's own terms are heard right."""
    if lesson is None:
        return None
    parts = [lesson.course.title if lesson.course else None, lesson.title, lesson.description]
    prompt = ". ".join(part.strip() for part in parts if part and part.strip())
    return prompt[:PROMPT_MAX_CHARS] or None


class WhisperTranscriber:
    """faster-whisper on the CPU, int8 (SYSTEM_DESIGN.md §5 #2). The model loads on first use."""

    def __init__(self, model: str, compute_type: str, cache_dir: Path, *, workers: int = 1) -> None:
        self._model_name = model
        self._compute_type = compute_type
        self._cache_dir = cache_dir / "whisper"
        self._workers = workers
        self._model: Any = None
        self._lock = threading.Lock()

    def transcribe(self, audio: Audio, prompt: str | None) -> list[Segment]:
        segments, _ = self._load().transcribe(
            audio, language=LANGUAGE, vad_filter=True, initial_prompt=prompt, beam_size=5
        )
        heard: list[Segment] = []
        for segment in segments:
            text = str(segment.text).strip()
            if not text:
                continue
            start_ms = max(0, round(float(segment.start) * 1000))
            end_ms = max(start_ms, round(float(segment.end) * 1000))
            confidence = round(math.exp(float(segment.avg_logprob)), 4)
            heard.append(Segment(start_ms, end_ms, text, confidence))
        return heard

    def _load(self) -> Any:
        with self._lock:
            if self._model is None:
                log.info(
                    "Loading Whisper %s (%s); the first run downloads it",
                    self._model_name,
                    self._compute_type,
                )
                # one model for every runner; with a single worker it would run their calls one at a time
                self._model = WhisperModel(
                    self._model_name,
                    device="cpu",
                    compute_type=self._compute_type,
                    download_root=str(self._cache_dir),
                    num_workers=self._workers,
                )
            return self._model
