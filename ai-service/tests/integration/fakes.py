"""In-memory stand-ins for the backend catalogue, the processed bucket, Whisper and the embedder."""

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from ai_service.catalogue.client import PAGE_SIZE, CatalogueUnavailable
from ai_service.catalogue.schemas import LESSON_READY, CatalogueCourse, CatalogueLesson, LessonPage
from ai_service.config import EMBEDDING_DIM
from ai_service.ingest.audio import Audio
from ai_service.ingest.types import Segment


@dataclass
class FakeCatalogue:
    """The backend's internal API: `lessons` answer by id, and the READY list pages through them."""

    lessons: dict[str, CatalogueLesson] = field(default_factory=dict)
    courses: dict[str, CatalogueCourse] = field(default_factory=dict)
    enrolled: set[tuple[str, str]] = field(default_factory=set)
    # READY by id but missing from the list, as a lesson that turned READY after the walk passed it.
    unlisted: set[str] = field(default_factory=set)
    page_size: int = PAGE_SIZE
    down: bool = False
    down_at_cursor: str | None = None
    # Lessons whose lookup by id fails while the rest of the catalogue answers.
    down_for: set[str] = field(default_factory=set)
    lookups: list[str] = field(default_factory=list)
    cursors: list[str | None] = field(default_factory=list)

    def add(self, *lessons: CatalogueLesson) -> None:
        for lesson in lessons:
            self.lessons[lesson.video_id] = lesson
            if lesson.course is not None:
                self.courses[lesson.course.id] = lesson.course

    async def get_lesson(self, video_id: str) -> CatalogueLesson | None:
        self.lookups.append(video_id)
        self._answer()
        if video_id in self.down_for:
            raise CatalogueUnavailable(f"GET /lessons/{video_id} answered 502")
        return self.lessons.get(video_id)

    async def list_ready_lessons(self, cursor: str | None = None, limit: int = PAGE_SIZE) -> LessonPage:
        self.cursors.append(cursor)
        self._answer()
        if cursor is not None and cursor == self.down_at_cursor:
            raise CatalogueUnavailable(f"GET /lessons?cursor={cursor} answered 502")
        ready = [
            lesson
            for lesson in self.lessons.values()
            if lesson.status == LESSON_READY and lesson.video_id not in self.unlisted
        ]
        start = int(cursor or 0)
        end = start + min(limit, self.page_size)
        return LessonPage(lessons=ready[start:end], next_cursor=str(end) if end < len(ready) else None)

    async def get_course(self, course_id: str) -> CatalogueCourse | None:
        self._answer()
        return self.courses.get(course_id)

    async def is_enrolled(self, user_id: str, course_id: str) -> bool:
        self._answer()
        return (user_id, course_id) in self.enrolled

    def _answer(self) -> None:
        if self.down:
            raise CatalogueUnavailable("GET /api/v1/internal failed: ConnectError")


class FakeAudio:
    """The processed bucket. `during_load` runs inside a load, as another process acting meanwhile would."""

    def __init__(self) -> None:
        self.error: Exception | None = None
        self.during_load: Callable[[], Awaitable[object]] | None = None
        self.hold: asyncio.Event | None = None
        self.loading = asyncio.Event()
        self.keys: list[str] = []

    async def load(self, master_key: str, workdir: Path) -> Audio:
        self.keys.append(master_key)
        self.loading.set()
        if self.during_load is not None:
            await self.during_load()
        if self.hold is not None:
            await self.hold.wait()
        if self.error is not None:
            raise self.error
        return np.zeros(16_000, dtype=np.float32)


class FakeTranscriber:
    def __init__(self, segments: Sequence[Segment]) -> None:
        self.segments = list(segments)
        self.error: Exception | None = None
        self.prompts: list[str | None] = []

    def transcribe(self, audio: Audio, prompt: str | None) -> list[Segment]:
        self.prompts.append(prompt)
        if self.error is not None:
            raise self.error
        return list(self.segments)


class FakeEmbedder:
    def __init__(self, model_name: str) -> None:
        self._model_name = model_name
        self.batches: list[list[str]] = []

    @property
    def model_name(self) -> str:
        return self._model_name

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        self.batches.append(list(texts))
        return [[0.125 * (index + 1)] * EMBEDDING_DIM for index in range(len(texts))]
