import time
from collections.abc import Callable
from typing import Protocol

from ai_service.auth.context import User
from ai_service.catalogue.schemas import CatalogueCourse, CatalogueLesson

ALLOW_TTL_SECONDS = 60.0
DENY_TTL_SECONDS = 10.0
CACHE_MAX_ENTRIES = 10_000


class EnrollmentSource(Protocol):
    async def is_enrolled(self, user_id: str, course_id: str) -> bool: ...


class AccessChecker:
    """Who may use what (SYSTEM_DESIGN.md §11.2). This service asks the catalogue owner; it never decides.

    Enrolment answers are cached in process: an allow for 60 s, a deny for 10 s, so a refund takes
    effect within a minute and a fresh purchase within seconds.
    """

    def __init__(self, enrollments: EnrollmentSource, clock: Callable[[], float] = time.monotonic) -> None:
        self._enrollments = enrollments
        self._clock = clock
        self._cache: dict[tuple[str, str, str], tuple[bool, float]] = {}

    async def has_access(self, tenant_id: str, user: User, course: CatalogueCourse) -> bool:
        if user.is_admin or course.instructor_id == user.id:
            return True
        key = (tenant_id, user.id, course.id)
        now = self._clock()
        cached = self._cache.get(key)
        if cached is not None and cached[1] > now:
            return cached[0]
        allowed = await self._enrollments.is_enrolled(user.id, course.id)
        if len(self._cache) >= CACHE_MAX_ENTRIES:
            self._evict(now)
        self._cache[key] = (allowed, now + (ALLOW_TTL_SECONDS if allowed else DENY_TTL_SECONDS))
        return allowed

    async def can_watch(self, tenant_id: str, user: User | None, lesson: CatalogueLesson) -> bool:
        """Captions follow playback: full access, or the free preview the backend reports (§11.2)."""
        if lesson.free_preview == "ANYONE":
            return True
        if user is None:
            return False
        if lesson.free_preview == "LOGGED_IN":
            return True
        return lesson.course is not None and await self.has_access(tenant_id, user, lesson.course)

    def _evict(self, now: float) -> None:
        for key in [key for key, (_, until) in self._cache.items() if until <= now]:
            del self._cache[key]
        if len(self._cache) >= CACHE_MAX_ENTRIES:
            self._cache.clear()
