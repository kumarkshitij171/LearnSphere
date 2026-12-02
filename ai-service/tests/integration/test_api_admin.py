"""The admin routes (SYSTEM_DESIGN.md §6.3, §29): overview, Reprocess and reconcile, and their audit rows."""

from datetime import datetime, timedelta

import httpx
import pytest

from ai_service.db.engine import SessionFactory
from ai_service.db.models import AssetErrorCode, AssetStatus
from ai_service.ingest.chunk import INDEX_VERSION
from tests.integration.fakes import FakeCatalogue
from tests.integration.support import (
    ADMIN_ID,
    COURSE_ID,
    LESSON,
    TENANT,
    V1,
    audit_rows,
    bearer,
    catalogue_lesson,
    derived_counts,
    enqueue,
    error_code,
    fetch,
    ready,
    scalar,
    set_columns,
    version,
)

pytestmark = pytest.mark.integration

OVERVIEW = "/api/v1/ai/admin/overview"
REPROCESS = f"/api/v1/ai/admin/lessons/{LESSON}/reprocess"
RECONCILE = "/api/v1/ai/admin/reconcile"

not_admins = pytest.mark.parametrize(
    ("role", "status", "code"),
    [(None, 401, "AUTH"), ("STUDENT", 403, "FORBIDDEN"), ("INSTRUCTOR", 403, "FORBIDDEN")],
    ids=["anonymous", "student", "instructor"],
)


def as_admin() -> dict[str, str]:
    return bearer(ADMIN_ID, "ADMIN")


def headers_for(role: str | None) -> dict[str, str]:
    return {} if role is None else bearer("someone", role)


def failed_run(scanned: int = 0, queued: int = 0, reindexed: int = 0, removed: int = 0) -> dict[str, object]:
    """The audit row of a reconcile the catalogue stopped: what it had changed, and why it stopped."""
    counts = {"scanned": scanned, "queued": queued, "reindexed": reindexed, "removed": removed}
    return {**counts, "error": "CATALOGUE_UNAVAILABLE"}


async def failed(
    sessions: SessionFactory, video_id: str, code: AssetErrorCode, minutes: int, tenant: str = TENANT
) -> None:
    await enqueue(sessions, version(video_id, tenant=tenant))
    await set_columns(
        sessions,
        video_id,
        tenant,
        status=AssetStatus.FAILED,
        error_code=code,
        error_message=f"{code}: detail",
        attempts=1,
        updated_at=V1 + timedelta(minutes=minutes),
    )


@not_admins
async def test_the_overview_is_for_admins_only(
    client: httpx.AsyncClient, role: str | None, status: int, code: str
) -> None:
    response = await client.get(OVERVIEW, headers=headers_for(role))

    assert (response.status_code, error_code(response)) == (status, code)


async def test_the_overview_counts_lessons_and_names_the_failed_ones(
    client: httpx.AsyncClient, catalogue: FakeCatalogue, sessions: SessionFactory
) -> None:
    for video_id, status, minutes in [
        ("lesson-waiting", AssetStatus.PENDING, 20),
        ("lesson-queued", AssetStatus.PENDING, 30),
        ("lesson-running", AssetStatus.PROCESSING, 10),
        ("lesson-done", AssetStatus.READY, 0),
        ("lesson-silent", AssetStatus.NO_AUDIO, 0),
        ("lesson-removed", AssetStatus.REMOVED, 0),
    ]:
        await enqueue(sessions, version(video_id))
        await set_columns(sessions, video_id, status=status, queued_at=V1 + timedelta(minutes=minutes))
    await failed(sessions, "lesson-broken", AssetErrorCode.CORRUPT_MEDIA, 5)
    await failed(sessions, "lesson-missing", AssetErrorCode.SOURCE_MISSING, 15)
    await failed(sessions, "lesson-elsewhere", AssetErrorCode.GAVE_UP, 25, tenant="acme")
    catalogue.add(catalogue_lesson("lesson-broken"))

    response = await client.get(OVERVIEW, headers=as_admin())

    assert response.status_code == 200
    lessons = response.json()["lessons"]
    assert lessons["counts"] == {"pending": 2, "processing": 1, "ready": 1, "noAudio": 1, "failed": 2}
    assert datetime.fromisoformat(lessons["oldestWaitingSince"]) == V1 + timedelta(minutes=10)
    assert [
        (lesson["videoId"], lesson["courseId"], lesson["title"], lesson["errorCode"], lesson["attempts"])
        for lesson in lessons["failedLessons"]
    ] == [
        ("lesson-missing", COURSE_ID, None, "SOURCE_MISSING", 1),
        ("lesson-broken", COURSE_ID, "Title of lesson-broken", "CORRUPT_MEDIA", 1),
    ]
    assert lessons["failedLessons"][0]["errorMessage"] == "SOURCE_MISSING: detail"


async def test_the_overview_leaves_titles_out_while_the_catalogue_is_down(
    client: httpx.AsyncClient, catalogue: FakeCatalogue, sessions: SessionFactory
) -> None:
    await failed(sessions, "lesson-broken", AssetErrorCode.CORRUPT_MEDIA, 5)
    catalogue.add(catalogue_lesson("lesson-broken"))
    catalogue.down = True

    response = await client.get(OVERVIEW, headers=as_admin())

    assert response.status_code == 200
    assert [
        (lesson["videoId"], lesson["title"]) for lesson in response.json()["lessons"]["failedLessons"]
    ] == [("lesson-broken", None)]


@not_admins
async def test_reprocess_is_for_admins_only(
    client: httpx.AsyncClient, sessions: SessionFactory, role: str | None, status: int, code: str
) -> None:
    await failed(sessions, LESSON, AssetErrorCode.CORRUPT_MEDIA, 0)

    response = await client.post(REPROCESS, headers=headers_for(role))

    assert (response.status_code, error_code(response)) == (status, code)
    assert (await fetch(sessions)).status == AssetStatus.FAILED
    assert await audit_rows(sessions) == []


async def test_reprocess_of_a_lesson_never_picked_up_is_404(
    client: httpx.AsyncClient, sessions: SessionFactory
) -> None:
    response = await client.post(REPROCESS, headers=as_admin())

    assert (response.status_code, error_code(response)) == (404, "NOT_FOUND")
    assert await audit_rows(sessions) == []


async def test_reprocess_of_a_removed_lesson_is_409(
    client: httpx.AsyncClient, sessions: SessionFactory
) -> None:
    await enqueue(sessions, version())
    await set_columns(sessions, status=AssetStatus.REMOVED)

    response = await client.post(REPROCESS, headers=as_admin())

    assert (response.status_code, error_code(response)) == (409, "LESSON_NOT_READY")
    assert (await fetch(sessions)).status == AssetStatus.REMOVED
    assert await audit_rows(sessions) == []


async def test_reprocess_starts_the_lesson_over_and_audits_it(
    client: httpx.AsyncClient, sessions: SessionFactory
) -> None:
    lesson = await ready(sessions)
    await set_columns(
        sessions,
        status=AssetStatus.FAILED,
        error_code=AssetErrorCode.CORRUPT_MEDIA,
        error_message="CorruptMedia: unreadable",
        attempts=1,
    )

    response = await client.post(REPROCESS, headers=as_admin())

    assert (response.status_code, response.json()) == (200, {"videoId": LESSON, "status": "PENDING"})
    row = await fetch(sessions)
    assert (row.status, row.attempts, row.error_code, row.error_message, row.transcript_at) == (
        AssetStatus.PENDING,
        0,
        None,
        None,
        None,
    )
    assert await derived_counts(sessions, lesson.key) == (0, 0)
    [event] = await audit_rows(sessions)
    assert (event.tenant_id, event.actor_id, event.actor_role, event.action) == (
        TENANT,
        ADMIN_ID,
        "ADMIN",
        "LESSON_REPROCESS",
    )
    assert (event.entity_type, event.entity_id) == ("lesson_asset", LESSON)
    assert event.before == {"status": "FAILED", "errorCode": "CORRUPT_MEDIA", "attempts": 1}
    assert event.after == {"status": "PENDING", "errorCode": None, "attempts": 0}


@not_admins
async def test_reconcile_is_for_admins_only(
    client: httpx.AsyncClient,
    catalogue: FakeCatalogue,
    sessions: SessionFactory,
    role: str | None,
    status: int,
    code: str,
) -> None:
    response = await client.post(RECONCILE, headers=headers_for(role))

    assert (response.status_code, error_code(response)) == (status, code)
    assert catalogue.cursors == []
    assert await audit_rows(sessions) == []


async def test_reconcile_reports_what_it_changed_and_audits_it(
    client: httpx.AsyncClient, catalogue: FakeCatalogue, sessions: SessionFactory
) -> None:
    await ready(sessions, "lesson-deleted")
    catalogue.add(catalogue_lesson("lesson-new"))

    response = await client.post(RECONCILE, headers=as_admin())

    counts = {"scanned": 1, "queued": 1, "reindexed": 0, "removed": 1}
    assert (response.status_code, response.json()) == (200, counts)
    assert (await fetch(sessions, "lesson-new")).status == AssetStatus.PENDING
    assert (await fetch(sessions, "lesson-deleted")).status == AssetStatus.REMOVED
    [event] = await audit_rows(sessions)
    assert (event.actor_id, event.actor_role, event.action, event.entity_type, event.entity_id) == (
        ADMIN_ID,
        "ADMIN",
        "RECONCILE",
        "tenant",
        TENANT,
    )
    assert (event.before, event.after) == (None, counts)


async def test_reconcile_with_the_catalogue_down_is_503_and_still_audited(
    client: httpx.AsyncClient, catalogue: FakeCatalogue, sessions: SessionFactory
) -> None:
    catalogue.down = True

    response = await client.post(RECONCILE, headers=as_admin())

    assert (response.status_code, error_code(response)) == (503, "CATALOGUE_UNAVAILABLE")
    [event] = await audit_rows(sessions)
    assert (event.actor_id, event.action, event.before, event.after) == (
        ADMIN_ID,
        "RECONCILE",
        None,
        failed_run(),
    )


async def test_reconcile_failing_on_a_later_page_audits_what_it_had_queued(
    client: httpx.AsyncClient, catalogue: FakeCatalogue, sessions: SessionFactory
) -> None:
    catalogue.add(*(catalogue_lesson(f"lesson-{n}") for n in range(4)))
    catalogue.page_size = 2
    catalogue.down_at_cursor = "2"

    response = await client.post(RECONCILE, headers=as_admin())

    assert (response.status_code, error_code(response)) == (503, "CATALOGUE_UNAVAILABLE")
    queued = await scalar(sessions, "SELECT array_agg(video_id ORDER BY video_id) FROM ai.lesson_assets")
    assert queued == ["lesson-0", "lesson-1"]
    [event] = await audit_rows(sessions)
    assert event.after == failed_run(scanned=2, queued=2)


async def test_reconcile_failing_while_it_removes_audits_every_count_so_far(
    client: httpx.AsyncClient, catalogue: FakeCatalogue, sessions: SessionFactory
) -> None:
    await ready(sessions, "lesson-old-index", index_version=INDEX_VERSION - 1)
    await ready(sessions, "lesson-deleted")
    await ready(sessions, "lesson-unreachable")
    catalogue.add(catalogue_lesson("lesson-old-index"), catalogue_lesson("lesson-new"))
    catalogue.down_for.add("lesson-unreachable")

    response = await client.post(RECONCILE, headers=as_admin())

    assert (response.status_code, error_code(response)) == (503, "CATALOGUE_UNAVAILABLE")
    assert (await fetch(sessions, "lesson-deleted")).status == AssetStatus.REMOVED
    assert (await fetch(sessions, "lesson-unreachable")).status == AssetStatus.READY
    [event] = await audit_rows(sessions)
    assert event.after == failed_run(scanned=2, queued=1, reindexed=1, removed=1)
