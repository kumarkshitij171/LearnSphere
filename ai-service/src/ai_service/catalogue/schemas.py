from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel

# Who may watch a lesson without full access, decided by the backend (its `freePreviewFor`).
FreePreview = Literal["ANYONE", "LOGGED_IN"]
LESSON_READY = "READY"
# Lesson ids are UUIDs and course ids cuids; anything else never reaches the catalogue.
ID_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"


class _CatalogueModel(BaseModel):
    model_config = ConfigDict(
        alias_generator=to_camel, validate_by_name=True, validate_by_alias=True, extra="ignore", frozen=True
    )


class CatalogueCourse(_CatalogueModel):
    id: str
    title: str
    is_published: bool
    instructor_id: str


class CatalogueLesson(_CatalogueModel):
    """The backend's internal lesson shape (backend SYSTEM_DESIGN.md §26.3)."""

    video_id: str
    course_id: str | None
    title: str
    description: str | None = None
    status: str
    hls_master_path: str | None = None
    ready_at: datetime | None = None
    duration: float | None = None
    position: int | None = None
    course: CatalogueCourse | None = None
    free_preview: FreePreview | None = None

    @property
    def is_ready(self) -> bool:
        return self.status == LESSON_READY and self.ready_at is not None and self.course_id is not None


class LessonPage(_CatalogueModel):
    lessons: list[CatalogueLesson]
    next_cursor: str | None = None
