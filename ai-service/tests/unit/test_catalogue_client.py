"""CatalogueClient against the backend's internal routes (backend controllers/internal.controller.ts)."""

from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime
from functools import partial
from typing import Any

import httpx
import pytest

from ai_service.catalogue.client import PAGE_SIZE, CatalogueClient, CatalogueUnavailable
from ai_service.catalogue.schemas import CatalogueCourse, CatalogueLesson, LessonPage
from tests.factories import INTERNAL_KEY, make_settings

VIDEO_ID = "6f1c2a9e-1b7d-4c3e-9a51-2f0d8e7b4c10"
COURSE_ID = "cm4a1course00000000000001"
INSTRUCTOR_ID = "cm4a1instructor0000000001"
CURSOR = "MTczMzEzMDQwMDAwMC42ZjFjMmE5ZQ"

# One lesson as getLessonForCatalogue answers it; the list route leaves out course and freePreview.
LESSON: dict[str, Any] = {
    "videoId": VIDEO_ID,
    "courseId": COURSE_ID,
    "title": "Ownership",
    "description": None,
    "duration": 754,
    "status": "READY",
    "hlsMasterPath": f"{VIDEO_ID}/master.m3u8",
    "readyAt": "2026-12-02T10:00:00.000Z",
    "createdAt": "2026-12-01T09:30:00.000Z",
    "position": 1,
}
COURSE: dict[str, Any] = {
    "id": COURSE_ID,
    "title": "Rust for Beginners",
    "isPublished": True,
    "instructorId": INSTRUCTOR_ID,
}
LESSON_BODY = {"success": True, "lesson": {**LESSON, "course": COURSE, "freePreview": "ANYONE"}}
LIST_BODY = {"success": True, "lessons": [{**LESSON, "position": None}], "nextCursor": CURSOR}
# The course route also carries order-service's pricing, which this service ignores.
COURSE_BODY = {
    "success": True,
    "course": {**COURSE, "price": "499", "currency": "INR", "amountMinor": 49_900},
}
ENROLLMENT = {
    "id": "cm4a1enrolment00000000001",
    "orderId": "ord_1",
    "source": "PURCHASE",
    "enrolledAt": "2026-11-30T12:00:00.000Z",
    "revokedAt": None,
}

EXPECTED_COURSE = CatalogueCourse(
    id=COURSE_ID, title="Rust for Beginners", is_published=True, instructor_id=INSTRUCTOR_ID
)

CALLS: dict[str, Callable[[CatalogueClient], Awaitable[object]]] = {
    "get_lesson": lambda catalogue: catalogue.get_lesson(VIDEO_ID),
    "list_ready_lessons": lambda catalogue: catalogue.list_ready_lessons(),
    "get_course": lambda catalogue: catalogue.get_course(COURSE_ID),
    "is_enrolled": lambda catalogue: catalogue.is_enrolled("user-1", COURSE_ID),
}


class Backend:
    """The backend's internal API as a MockTransport handler: one canned answer, every request kept."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self._status = 500
        self._content = b""
        self._error: type[httpx.TransportError] | None = None

    def answer(self, status: int = 200, *, json: object = None, content: bytes = b"") -> None:
        self._status = status
        self._content = content if json is None else httpx.Response(status, json=json).content

    def fail(self, error: type[httpx.TransportError]) -> None:
        self._error = error

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self._error is not None:
            raise self._error("simulated", request=request)
        return httpx.Response(self._status, content=self._content)


@pytest.fixture
def backend() -> Backend:
    return Backend()


@pytest.fixture
async def catalogue(backend: Backend) -> AsyncIterator[CatalogueClient]:
    client = CatalogueClient(
        httpx.AsyncClient(transport=httpx.MockTransport(backend), base_url="http://backend.test")
    )
    yield client
    await client.aclose()


async def test_get_lesson_reads_the_lesson_its_course_and_free_preview(
    catalogue: CatalogueClient, backend: Backend
) -> None:
    backend.answer(json=LESSON_BODY)
    assert await catalogue.get_lesson(VIDEO_ID) == CatalogueLesson(
        video_id=VIDEO_ID,
        course_id=COURSE_ID,
        title="Ownership",
        description=None,
        status="READY",
        hls_master_path=f"{VIDEO_ID}/master.m3u8",
        ready_at=datetime(2026, 12, 2, 10, tzinfo=UTC),
        duration=754,
        position=1,
        course=EXPECTED_COURSE,
        free_preview="ANYONE",
    )
    assert [request.url.path for request in backend.requests] == [f"/api/v1/internal/lessons/{VIDEO_ID}"]


async def test_a_lesson_free_to_no_one_reads_as_no_free_preview(
    catalogue: CatalogueClient, backend: Backend
) -> None:
    backend.answer(json={"success": True, "lesson": {**LESSON, "course": COURSE, "freePreview": None}})
    lesson = await catalogue.get_lesson(VIDEO_ID)
    assert lesson is not None
    assert lesson.free_preview is None


async def test_an_unknown_lesson_is_none(catalogue: CatalogueClient, backend: Backend) -> None:
    backend.answer(404, json={"success": False, "message": "Lesson not found"})
    assert await catalogue.get_lesson(VIDEO_ID) is None


async def test_list_ready_lessons_reads_one_page(catalogue: CatalogueClient, backend: Backend) -> None:
    backend.answer(json=LIST_BODY)
    page = await catalogue.list_ready_lessons()
    assert page.next_cursor == CURSOR
    assert [(lesson.video_id, lesson.position, lesson.course) for lesson in page.lessons] == [
        (VIDEO_ID, None, None)
    ]
    request = backend.requests[0]
    assert request.url.path == "/api/v1/internal/lessons"
    assert dict(request.url.params) == {"status": "READY", "limit": str(PAGE_SIZE)}


async def test_list_ready_lessons_passes_the_cursor_and_limit(
    catalogue: CatalogueClient, backend: Backend
) -> None:
    backend.answer(json={"success": True, "lessons": [], "nextCursor": None})
    assert await catalogue.list_ready_lessons(CURSOR, limit=50) == LessonPage(lessons=[], next_cursor=None)
    assert dict(backend.requests[0].url.params) == {"status": "READY", "limit": "50", "cursor": CURSOR}


async def test_a_lesson_list_that_answers_404_is_unavailable_not_empty(
    catalogue: CatalogueClient, backend: Backend
) -> None:
    backend.answer(404, json={"success": False, "message": "Not found"})
    with pytest.raises(CatalogueUnavailable):
        await catalogue.list_ready_lessons()


async def test_get_course_reads_the_course_and_ignores_its_pricing(
    catalogue: CatalogueClient, backend: Backend
) -> None:
    backend.answer(json=COURSE_BODY)
    assert await catalogue.get_course(COURSE_ID) == EXPECTED_COURSE
    assert backend.requests[0].url.path == f"/api/v1/internal/courses/{COURSE_ID}"


async def test_an_unknown_course_is_none(catalogue: CatalogueClient, backend: Backend) -> None:
    backend.answer(404, json={"success": False, "message": "Course not found"})
    assert await catalogue.get_course(COURSE_ID) is None


@pytest.mark.parametrize(
    ("body", "enrolled"),
    [
        ({"success": True, "enrolled": True, "enrollment": ENROLLMENT}, True),
        (
            {
                "success": True,
                "enrolled": False,
                "enrollment": {**ENROLLMENT, "revokedAt": "2026-12-01T08:00:00.000Z"},
            },
            False,
        ),
        ({"success": True, "enrolled": False, "enrollment": None}, False),
        ({"success": True, "enrolled": "true", "enrollment": ENROLLMENT}, False),
        ({"success": True}, False),
    ],
    ids=["enrolled", "revoked", "never-enrolled", "a-string-is-not-true", "no-answer"],
)
async def test_is_enrolled_believes_only_enrolled_true(
    catalogue: CatalogueClient, backend: Backend, body: dict[str, Any], enrolled: bool
) -> None:
    backend.answer(json=body)
    assert await catalogue.is_enrolled("user-1", COURSE_ID) is enrolled
    assert backend.requests[0].url.path == f"/api/v1/internal/enrollments/user-1/{COURSE_ID}"


@pytest.mark.parametrize("call", list(CALLS.values()), ids=list(CALLS))
@pytest.mark.parametrize("status", [500, 502, 503, 401, 400])
async def test_every_call_fails_closed_on_a_status_other_than_200_or_404(
    catalogue: CatalogueClient,
    backend: Backend,
    call: Callable[[CatalogueClient], Awaitable[object]],
    status: int,
) -> None:
    backend.answer(status, json={"success": False, "message": "no"})
    with pytest.raises(CatalogueUnavailable):
        await call(catalogue)


@pytest.mark.parametrize("call", list(CALLS.values()), ids=list(CALLS))
@pytest.mark.parametrize("error", [httpx.ConnectError, httpx.ReadTimeout, httpx.RemoteProtocolError])
async def test_every_call_fails_closed_when_the_backend_is_unreachable(
    catalogue: CatalogueClient,
    backend: Backend,
    call: Callable[[CatalogueClient], Awaitable[object]],
    error: type[httpx.TransportError],
) -> None:
    backend.fail(error)
    with pytest.raises(CatalogueUnavailable):
        await call(catalogue)


@pytest.mark.parametrize(
    "content",
    [b"<html>502 Bad Gateway</html>", b"", b"[]", b"null", b'"ok"', b"42"],
    ids=["html", "empty", "a-list", "null", "a-string", "a-number"],
)
async def test_a_200_whose_body_is_not_a_json_object_is_unavailable(
    catalogue: CatalogueClient, backend: Backend, content: bytes
) -> None:
    backend.answer(200, content=content)
    with pytest.raises(CatalogueUnavailable):
        await catalogue.get_lesson(VIDEO_ID)


@pytest.mark.parametrize(
    "lesson",
    [
        None,
        {"videoId": VIDEO_ID},
        {**LESSON, "freePreview": "EVERYONE"},
        {**LESSON, "readyAt": "yesterday"},
        {**LESSON, "course": {"id": COURSE_ID}},
    ],
    ids=["missing", "fields-missing", "unknown-free-preview", "bad-date", "course-incomplete"],
)
async def test_a_lesson_that_no_longer_matches_the_schema_is_unavailable(
    catalogue: CatalogueClient, backend: Backend, lesson: object
) -> None:
    backend.answer(json={"success": True, "lesson": lesson})
    with pytest.raises(CatalogueUnavailable):
        await catalogue.get_lesson(VIDEO_ID)


async def test_a_course_that_no_longer_matches_the_schema_is_unavailable(
    catalogue: CatalogueClient, backend: Backend
) -> None:
    backend.answer(json={"success": True, "course": {"id": COURSE_ID, "title": "Rust for Beginners"}})
    with pytest.raises(CatalogueUnavailable):
        await catalogue.get_course(COURSE_ID)


async def test_a_lesson_page_that_no_longer_matches_the_schema_is_unavailable(
    catalogue: CatalogueClient, backend: Backend
) -> None:
    backend.answer(json={"success": True, "lessons": "none", "nextCursor": None})
    with pytest.raises(CatalogueUnavailable):
        await catalogue.list_ready_lessons()


async def test_ids_are_quoted_into_a_single_path_segment(
    catalogue: CatalogueClient, backend: Backend
) -> None:
    backend.answer(404, content=b"")
    await catalogue.get_lesson("a/b c?d#e%f")
    await catalogue.get_course("../x")
    await catalogue.is_enrolled("user/1", "course 2")
    assert [request.url.raw_path for request in backend.requests] == [
        b"/api/v1/internal/lessons/a%2Fb%20c%3Fd%23e%25f",
        b"/api/v1/internal/courses/%2E%2E%2Fx",
        b"/api/v1/internal/enrollments/user%2F1/course%202",
    ]


async def test_a_dot_in_an_id_is_encoded_so_no_segment_reads_as_a_path_step(
    catalogue: CatalogueClient, backend: Backend
) -> None:
    backend.answer(404, content=b"")
    await catalogue.get_lesson("..")
    await catalogue.get_course(".")
    await catalogue.get_lesson("a.b")
    await catalogue.is_enrolled("..", ".")
    assert [request.url.raw_path for request in backend.requests] == [
        b"/api/v1/internal/lessons/%2E%2E",
        b"/api/v1/internal/courses/%2E",
        b"/api/v1/internal/lessons/a%2Eb",
        b"/api/v1/internal/enrollments/%2E%2E/%2E",
    ]


async def test_from_settings_calls_the_configured_backend_with_the_internal_api_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"success": True, "enrolled": True, "enrollment": ENROLLMENT})

    mocked = partial(httpx.AsyncClient, transport=httpx.MockTransport(handler))
    monkeypatch.setattr(httpx, "AsyncClient", mocked)
    settings = make_settings(catalogue_base_url="http://backend.internal:5000", catalogue_timeout_seconds=1.5)
    catalogue = CatalogueClient.from_settings(settings)
    try:
        assert await catalogue.is_enrolled("user-1", COURSE_ID)
    finally:
        await catalogue.aclose()

    request = seen[0]
    assert request.headers["X-Internal-Api-Key"] == INTERNAL_KEY
    assert str(request.url) == f"http://backend.internal:5000/api/v1/internal/enrollments/user-1/{COURSE_ID}"
    assert request.extensions["timeout"] == {"connect": 1.5, "read": 1.5, "write": 1.5, "pool": 1.5}
