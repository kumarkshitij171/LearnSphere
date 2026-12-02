"""Stand-ins shared by the unit tests: nothing here reaches a network, a database or a model."""

from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import async_sessionmaker

from ai_service.auth.jwt import AccessTokenVerifier
from ai_service.catalogue.access import AccessChecker
from ai_service.catalogue.client import PAGE_SIZE, Catalogue
from ai_service.catalogue.schemas import CatalogueCourse, CatalogueLesson, FreePreview, LessonPage
from ai_service.config import Settings
from ai_service.state import AppState
from tests.factories import SECRET, make_settings

READY_AT = datetime(2026, 12, 2, 10, 0, tzinfo=UTC)


class FakeClock:
    """A clock the test moves by hand."""

    def __init__(self, now: float = 1_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class FakeEnrollments:
    """An EnrollmentSource that records every question it is asked."""

    def __init__(self) -> None:
        self.enrolled: set[tuple[str, str]] = set()
        self.calls: list[tuple[str, str]] = []
        self.error: Exception | None = None

    async def is_enrolled(self, user_id: str, course_id: str) -> bool:
        self.calls.append((user_id, course_id))
        if self.error is not None:
            raise self.error
        return (user_id, course_id) in self.enrolled


class EmptyCatalogue:
    """A Catalogue that knows no course and no lesson."""

    async def get_lesson(self, video_id: str) -> CatalogueLesson | None:
        return None

    async def list_ready_lessons(self, cursor: str | None = None, limit: int = PAGE_SIZE) -> LessonPage:
        return LessonPage(lessons=[])

    async def get_course(self, course_id: str) -> CatalogueCourse | None:
        return None

    async def is_enrolled(self, user_id: str, course_id: str) -> bool:
        return False


def make_course(
    course_id: str = "course-1", *, instructor_id: str = "instructor-1", title: str = "Rust for Beginners"
) -> CatalogueCourse:
    return CatalogueCourse(id=course_id, title=title, is_published=True, instructor_id=instructor_id)


COURSE = make_course()


def make_lesson(
    *,
    video_id: str = "vid-1",
    course: CatalogueCourse | None = COURSE,
    status: str = "READY",
    ready_at: datetime | None = READY_AT,
    duration: float | None = 754,
    title: str = "Ownership",
    description: str | None = None,
    free_preview: FreePreview | None = None,
) -> CatalogueLesson:
    """A lesson as the backend's by-id route describes it."""
    return CatalogueLesson(
        video_id=video_id,
        course_id=None if course is None else course.id,
        title=title,
        description=description,
        status=status,
        hls_master_path=f"{video_id}/master.m3u8",
        ready_at=ready_at,
        duration=duration,
        course=course,
        free_preview=free_preview,
    )


def make_app_state(
    enrollments: FakeEnrollments | None = None,
    *,
    settings: Settings | None = None,
    catalogue: Catalogue | None = None,
) -> AppState:
    """A real token verifier; stand-ins for everything that would leave the process."""
    return AppState(
        settings=settings or make_settings(),
        verifier=AccessTokenVerifier(SECRET),
        catalogue=catalogue or EmptyCatalogue(),
        access=AccessChecker(enrollments or FakeEnrollments()),
        sessions=async_sessionmaker(),
    )
