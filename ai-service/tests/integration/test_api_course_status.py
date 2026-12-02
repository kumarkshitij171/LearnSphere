"""GET /courses/{courseId}/lessons/status (SYSTEM_DESIGN.md §6.3): Studio's per-lesson AI status."""

from datetime import datetime, timedelta

import httpx
import pytest

from ai_service.db.engine import SessionFactory
from ai_service.db.models import AssetErrorCode, AssetStatus
from tests.integration.fakes import FakeCatalogue
from tests.integration.support import (
    ADMIN_ID,
    COURSE,
    COURSE_ID,
    INSTRUCTOR_ID,
    STUDENT_ID,
    V1,
    bearer,
    enqueue,
    error_code,
    ready,
    set_columns,
    version,
)

pytestmark = pytest.mark.integration

URL = f"/api/v1/ai/courses/{COURSE_ID}/lessons/status"


async def test_an_unknown_course_is_404(client: httpx.AsyncClient) -> None:
    response = await client.get(URL, headers=bearer(ADMIN_ID, "ADMIN"))

    assert (response.status_code, error_code(response)) == (404, "NOT_FOUND")


@pytest.mark.parametrize(
    ("user_id", "role", "status", "code"),
    [
        (None, None, 401, "AUTH"),
        (STUDENT_ID, "STUDENT", 403, "FORBIDDEN"),
        ("teacher-2", "INSTRUCTOR", 403, "FORBIDDEN"),
    ],
    ids=["anonymous", "enrolled-student", "another-instructor"],
)
async def test_only_the_course_s_instructor_and_admins_may_look(
    client: httpx.AsyncClient,
    catalogue: FakeCatalogue,
    user_id: str | None,
    role: str | None,
    status: int,
    code: str,
) -> None:
    catalogue.courses[COURSE_ID] = COURSE
    catalogue.enrolled.add((STUDENT_ID, COURSE_ID))
    headers = {} if user_id is None or role is None else bearer(user_id, role)

    response = await client.get(URL, headers=headers)

    assert (response.status_code, error_code(response)) == (status, code)


@pytest.mark.parametrize(("user_id", "role"), [(INSTRUCTOR_ID, "INSTRUCTOR"), (ADMIN_ID, "ADMIN")])
async def test_the_instructor_and_admins_see_each_lesson_s_status(
    client: httpx.AsyncClient, catalogue: FakeCatalogue, sessions: SessionFactory, user_id: str, role: str
) -> None:
    catalogue.courses[COURSE_ID] = COURSE
    await ready(sessions, "lesson-a")
    await enqueue(sessions, version("lesson-b"))
    await set_columns(
        sessions, "lesson-b", status=AssetStatus.FAILED, error_code=AssetErrorCode.SOURCE_MISSING
    )
    # Indexing gave up after the transcript was written: captions still play.
    await ready(sessions, "lesson-c")
    await set_columns(sessions, "lesson-c", status=AssetStatus.FAILED, error_code=AssetErrorCode.GAVE_UP)
    await enqueue(sessions, version("lesson-d"))
    for minutes, video_id in enumerate(["lesson-a", "lesson-b", "lesson-c", "lesson-d"]):
        await set_columns(sessions, video_id, created_at=V1 + timedelta(minutes=minutes))
    await enqueue(sessions, version("lesson-removed"))
    await set_columns(sessions, "lesson-removed", status=AssetStatus.REMOVED)
    await enqueue(sessions, version("lesson-other-course", course_id="course-2"))

    response = await client.get(URL, headers=bearer(user_id, role))

    assert response.status_code == 200
    lessons = response.json()["lessons"]
    assert [(lesson["videoId"], lesson["status"], lesson["errorCode"]) for lesson in lessons] == [
        ("lesson-a", "READY", None),
        ("lesson-b", "FAILED", "SOURCE_MISSING"),
        ("lesson-c", "READY", None),
        ("lesson-d", "PENDING", None),
    ]
    assert all(isinstance(datetime.fromisoformat(lesson["updatedAt"]), datetime) for lesson in lessons)
