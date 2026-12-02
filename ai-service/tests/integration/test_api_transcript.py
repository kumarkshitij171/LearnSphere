"""GET /lessons/{videoId}/transcript (SYSTEM_DESIGN.md §8.1, §11.2): captions for anyone who can watch."""

import httpx
import pytest
from sqlalchemy import func

from ai_service.db.engine import SessionFactory
from ai_service.db.models import AssetStatus
from tests.factories import access_token
from tests.integration.fakes import FakeCatalogue
from tests.integration.support import (
    ADMIN_ID,
    COURSE_ID,
    DURATION_MS,
    INSTRUCTOR_ID,
    LESSON,
    SEGMENTS,
    STUDENT_ID,
    V1,
    V2,
    bearer,
    catalogue_lesson,
    enqueue,
    error_code,
    fetch,
    ready,
    set_columns,
    tombstone,
    version,
)

pytestmark = pytest.mark.integration

URL = f"/api/v1/ai/lessons/{LESSON}/transcript"
PENDING: dict[str, object] = {"status": "PENDING", "segments": [], "summary": None}


async def test_an_unknown_lesson_is_404(client: httpx.AsyncClient) -> None:
    response = await client.get(URL, headers=bearer(STUDENT_ID))

    assert (response.status_code, error_code(response)) == (404, "NOT_FOUND")


async def test_a_paid_lesson_asks_an_anonymous_viewer_to_sign_in(
    client: httpx.AsyncClient, catalogue: FakeCatalogue
) -> None:
    catalogue.add(catalogue_lesson())

    response = await client.get(URL)

    assert (response.status_code, error_code(response)) == (401, "AUTH")


async def test_a_paid_lesson_is_forbidden_without_access(
    client: httpx.AsyncClient, catalogue: FakeCatalogue
) -> None:
    catalogue.add(catalogue_lesson())

    response = await client.get(URL, headers=bearer(STUDENT_ID))

    assert (response.status_code, error_code(response)) == (403, "FORBIDDEN")


async def test_anyone_can_read_the_free_first_lesson(
    client: httpx.AsyncClient, catalogue: FakeCatalogue
) -> None:
    catalogue.add(catalogue_lesson(free_preview="ANYONE"))

    response = await client.get(URL)

    assert (response.status_code, response.json()) == (200, PENDING)


async def test_any_signed_in_viewer_can_read_a_free_preview(
    client: httpx.AsyncClient, catalogue: FakeCatalogue
) -> None:
    catalogue.add(catalogue_lesson(free_preview="LOGGED_IN"))

    assert (await client.get(URL)).status_code == 401
    assert (await client.get(URL, headers=bearer(STUDENT_ID))).status_code == 200


@pytest.mark.parametrize(
    ("user_id", "role"),
    [(STUDENT_ID, "STUDENT"), (INSTRUCTOR_ID, "INSTRUCTOR"), (ADMIN_ID, "ADMIN")],
    ids=["enrolled", "instructor", "admin"],
)
async def test_full_access_reads_a_paid_lesson(
    client: httpx.AsyncClient, catalogue: FakeCatalogue, user_id: str, role: str
) -> None:
    catalogue.add(catalogue_lesson())
    catalogue.enrolled.add((STUDENT_ID, COURSE_ID))

    response = await client.get(URL, headers=bearer(user_id, role))

    assert (response.status_code, response.json()) == (200, PENDING)


async def test_a_bad_token_is_401_even_on_a_free_lesson(
    client: httpx.AsyncClient, catalogue: FakeCatalogue
) -> None:
    catalogue.add(catalogue_lesson(free_preview="ANYONE"))
    expired = access_token(STUDENT_ID, ttl=-60)

    response = await client.get(URL, headers={"Authorization": f"Bearer {expired}"})

    assert (response.status_code, error_code(response)) == (401, "AUTH")


async def test_a_lesson_that_is_not_ready_is_409(client: httpx.AsyncClient, catalogue: FakeCatalogue) -> None:
    catalogue.add(catalogue_lesson(status="TRANSCODING", ready_at=None))

    response = await client.get(URL, headers=bearer(ADMIN_ID, "ADMIN"))

    assert (response.status_code, error_code(response)) == (409, "LESSON_NOT_READY")


async def test_a_ready_lesson_with_no_asset_reads_pending_and_is_queued(
    client: httpx.AsyncClient, catalogue: FakeCatalogue, sessions: SessionFactory
) -> None:
    catalogue.add(catalogue_lesson(free_preview="ANYONE"))

    response = await client.get(URL)

    assert (response.status_code, response.json()) == (200, PENDING)
    row = await fetch(sessions)
    assert (row.status, row.course_id, row.source_version, row.hls_master_path, row.duration_ms) == (
        AssetStatus.PENDING,
        COURSE_ID,
        V1,
        f"{LESSON}/master.m3u8",
        DURATION_MS,
    )


async def test_a_ready_transcript_returns_its_segments_in_order(
    client: httpx.AsyncClient, catalogue: FakeCatalogue, sessions: SessionFactory
) -> None:
    catalogue.add(catalogue_lesson(free_preview="ANYONE"))
    await ready(sessions)

    response = await client.get(URL)

    assert response.status_code == 200
    assert response.json() == {
        "status": "READY",
        "segments": [{"startMs": s.start_ms, "endMs": s.end_ms, "text": s.text} for s in SEGMENTS],
        "summary": None,
    }


async def test_an_asset_for_an_older_version_reads_pending_and_the_new_one_is_queued(
    client: httpx.AsyncClient, catalogue: FakeCatalogue, sessions: SessionFactory
) -> None:
    catalogue.add(catalogue_lesson(free_preview="ANYONE", ready_at=V2))
    await ready(sessions)

    response = await client.get(URL)

    assert (response.status_code, response.json()) == (200, PENDING)
    row = await fetch(sessions)
    assert (row.status, row.source_version, row.transcript_at) == (AssetStatus.PENDING, V2, None)


async def test_a_tombstone_of_the_version_the_catalogue_has_ready_reads_pending_and_is_queued(
    client: httpx.AsyncClient, catalogue: FakeCatalogue, sessions: SessionFactory
) -> None:
    catalogue.add(catalogue_lesson(free_preview="ANYONE"))
    await tombstone(sessions)

    response = await client.get(URL)

    assert (response.status_code, response.json()) == (200, PENDING)
    row = await fetch(sessions)
    assert (row.status, row.source_version) == (AssetStatus.PENDING, V1)


async def test_a_lesson_whose_duration_the_column_cannot_hold_is_still_queued(
    client: httpx.AsyncClient, catalogue: FakeCatalogue, sessions: SessionFactory
) -> None:
    catalogue.add(catalogue_lesson(free_preview="ANYONE", duration=3_000_000.0))

    response = await client.get(URL)

    assert (response.status_code, response.json()) == (200, PENDING)
    row = await fetch(sessions)
    assert (row.status, row.duration_ms) == (AssetStatus.PENDING, None)


@pytest.mark.parametrize(
    ("status", "with_transcript", "shown"),
    [
        (AssetStatus.PROCESSING, False, "PROCESSING"),
        (AssetStatus.NO_AUDIO, True, "NO_AUDIO"),
        (AssetStatus.FAILED, False, "FAILED"),
        (AssetStatus.PENDING, True, "READY"),
    ],
    ids=["processing", "no-audio", "failed", "reindexing"],
)
async def test_the_viewer_sees_the_captions_status(
    client: httpx.AsyncClient,
    catalogue: FakeCatalogue,
    sessions: SessionFactory,
    status: AssetStatus,
    with_transcript: bool,
    shown: str,
) -> None:
    catalogue.add(catalogue_lesson(free_preview="ANYONE"))
    await enqueue(sessions, version())
    await set_columns(sessions, status=status, transcript_at=func.now() if with_transcript else None)

    response = await client.get(URL)

    assert response.json()["status"] == shown


async def test_transcripts_are_private_and_never_stored(
    client: httpx.AsyncClient, catalogue: FakeCatalogue
) -> None:
    catalogue.add(catalogue_lesson(free_preview="ANYONE"))

    response = await client.get(URL)

    assert response.headers["cache-control"] == "private, no-store"


async def test_an_id_outside_the_pattern_never_reaches_the_catalogue(
    client: httpx.AsyncClient, catalogue: FakeCatalogue
) -> None:
    response = await client.get("/api/v1/ai/lessons/lesson.1/transcript")

    assert (response.status_code, error_code(response)) == (400, "VALIDATION")
    assert catalogue.lookups == []


async def test_the_catalogue_being_down_is_503(client: httpx.AsyncClient, catalogue: FakeCatalogue) -> None:
    catalogue.down = True

    response = await client.get(URL)

    assert (response.status_code, error_code(response)) == (503, "CATALOGUE_UNAVAILABLE")
