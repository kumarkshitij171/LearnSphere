"""AccessChecker: who may watch a lesson (SYSTEM_DESIGN.md §11.2), and its enrolment cache."""

import pytest

from ai_service.auth.context import User
from ai_service.catalogue import access
from ai_service.catalogue.access import ALLOW_TTL_SECONDS, DENY_TTL_SECONDS, AccessChecker
from ai_service.catalogue.client import CatalogueUnavailable
from tests.unit.fakes import COURSE, FakeClock, FakeEnrollments, make_course, make_lesson

TENANT = "learnsphere"
STUDENT = User("student-1", "STUDENT")
ADMIN = User("admin-1", "ADMIN")
OWNER = User(COURSE.instructor_id, "INSTRUCTOR")
OTHER_INSTRUCTOR = User("instructor-2", "INSTRUCTOR")


def student(user_id: str) -> User:
    return User(user_id, "STUDENT")


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def enrollments() -> FakeEnrollments:
    return FakeEnrollments()


@pytest.fixture
def checker(enrollments: FakeEnrollments, clock: FakeClock) -> AccessChecker:
    return AccessChecker(enrollments, clock)


async def test_anyone_may_watch_a_preview_free_for_anyone(
    checker: AccessChecker, enrollments: FakeEnrollments
) -> None:
    lesson = make_lesson(free_preview="ANYONE")
    assert await checker.can_watch(TENANT, None, lesson)
    assert await checker.can_watch(TENANT, STUDENT, lesson)
    assert enrollments.calls == []


async def test_a_logged_in_preview_refuses_an_anonymous_viewer(checker: AccessChecker) -> None:
    assert not await checker.can_watch(TENANT, None, make_lesson(free_preview="LOGGED_IN"))


@pytest.mark.parametrize("user", [STUDENT, OTHER_INSTRUCTOR, ADMIN])
async def test_a_logged_in_preview_admits_any_signed_in_user(
    checker: AccessChecker, enrollments: FakeEnrollments, user: User
) -> None:
    assert await checker.can_watch(TENANT, user, make_lesson(free_preview="LOGGED_IN"))
    assert enrollments.calls == []


async def test_a_paid_lesson_refuses_an_anonymous_viewer(
    checker: AccessChecker, enrollments: FakeEnrollments
) -> None:
    assert not await checker.can_watch(TENANT, None, make_lesson())
    assert enrollments.calls == []


async def test_a_paid_lesson_admits_an_enrolled_student(
    checker: AccessChecker, enrollments: FakeEnrollments
) -> None:
    enrollments.enrolled.add((STUDENT.id, COURSE.id))
    assert await checker.can_watch(TENANT, STUDENT, make_lesson())


async def test_a_paid_lesson_refuses_a_student_who_is_not_enrolled(
    checker: AccessChecker, enrollments: FakeEnrollments
) -> None:
    assert not await checker.can_watch(TENANT, STUDENT, make_lesson())
    assert enrollments.calls == [(STUDENT.id, COURSE.id)]


@pytest.mark.parametrize("user", [ADMIN, OWNER], ids=["admin", "the-course's-instructor"])
async def test_an_admin_and_the_courses_instructor_need_no_enrolment(
    checker: AccessChecker, enrollments: FakeEnrollments, user: User
) -> None:
    assert await checker.can_watch(TENANT, user, make_lesson())
    assert enrollments.calls == []


async def test_another_instructor_needs_an_enrolment_like_a_student(
    checker: AccessChecker, enrollments: FakeEnrollments
) -> None:
    assert not await checker.can_watch(TENANT, OTHER_INSTRUCTOR, make_lesson())
    assert enrollments.calls == [(OTHER_INSTRUCTOR.id, COURSE.id)]


async def test_another_instructor_who_enrolled_may_watch(
    checker: AccessChecker, enrollments: FakeEnrollments
) -> None:
    enrollments.enrolled.add((OTHER_INSTRUCTOR.id, COURSE.id))
    assert await checker.can_watch(TENANT, OTHER_INSTRUCTOR, make_lesson())


async def test_a_paid_lesson_outside_any_course_is_refused(
    checker: AccessChecker, enrollments: FakeEnrollments
) -> None:
    assert not await checker.can_watch(TENANT, STUDENT, make_lesson(course=None))
    assert enrollments.calls == []


async def test_an_allow_is_cached_for_60_seconds(
    checker: AccessChecker, enrollments: FakeEnrollments, clock: FakeClock
) -> None:
    enrollments.enrolled.add((STUDENT.id, COURSE.id))
    assert await checker.has_access(TENANT, STUDENT, COURSE)
    enrollments.enrolled.clear()
    clock.advance(ALLOW_TTL_SECONDS - 1)
    assert await checker.has_access(TENANT, STUDENT, COURSE)
    clock.advance(1)
    assert not await checker.has_access(TENANT, STUDENT, COURSE)
    assert len(enrollments.calls) == 2


async def test_a_deny_is_cached_for_10_seconds(
    checker: AccessChecker, enrollments: FakeEnrollments, clock: FakeClock
) -> None:
    assert not await checker.has_access(TENANT, STUDENT, COURSE)
    enrollments.enrolled.add((STUDENT.id, COURSE.id))
    clock.advance(DENY_TTL_SECONDS - 1)
    assert not await checker.has_access(TENANT, STUDENT, COURSE)
    clock.advance(1)
    assert await checker.has_access(TENANT, STUDENT, COURSE)
    assert len(enrollments.calls) == 2


async def test_answers_are_cached_per_tenant_user_and_course(
    checker: AccessChecker, enrollments: FakeEnrollments
) -> None:
    await checker.has_access(TENANT, STUDENT, COURSE)
    await checker.has_access("another-tenant", STUDENT, COURSE)
    await checker.has_access(TENANT, student("student-2"), COURSE)
    await checker.has_access(TENANT, STUDENT, make_course("course-2"))
    await checker.has_access(TENANT, STUDENT, COURSE)
    assert len(enrollments.calls) == 4


async def test_a_full_cache_makes_room_by_dropping_expired_answers(
    checker: AccessChecker, enrollments: FakeEnrollments, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(access, "CACHE_MAX_ENTRIES", 3)
    enrollments.enrolled.update({("u2", COURSE.id), ("u3", COURSE.id)})
    for user_id in ("u1", "u2", "u3"):
        await checker.has_access(TENANT, student(user_id), COURSE)
    clock.advance(DENY_TTL_SECONDS)  # u1's deny has expired; the two allows have not
    await checker.has_access(TENANT, student("u4"), COURSE)
    await checker.has_access(TENANT, student("u2"), COURSE)
    assert enrollments.calls.count(("u2", COURSE.id)) == 1


async def test_a_cache_full_of_live_answers_is_cleared_rather_than_grown(
    checker: AccessChecker, enrollments: FakeEnrollments, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(access, "CACHE_MAX_ENTRIES", 3)
    for user_id in ("u1", "u2", "u3", "u4"):
        await checker.has_access(TENANT, student(user_id), COURSE)
    await checker.has_access(TENANT, student("u1"), COURSE)
    await checker.has_access(TENANT, student("u4"), COURSE)
    assert enrollments.calls.count(("u1", COURSE.id)) == 2
    assert enrollments.calls.count(("u4", COURSE.id)) == 1


async def test_a_catalogue_outage_propagates_and_is_not_cached(
    checker: AccessChecker, enrollments: FakeEnrollments
) -> None:
    enrollments.error = CatalogueUnavailable("the enrolment lookup answered 502")
    with pytest.raises(CatalogueUnavailable):
        await checker.can_watch(TENANT, STUDENT, make_lesson())
    enrollments.error = None
    enrollments.enrolled.add((STUDENT.id, COURSE.id))
    assert await checker.can_watch(TENANT, STUDENT, make_lesson())
    assert len(enrollments.calls) == 2
