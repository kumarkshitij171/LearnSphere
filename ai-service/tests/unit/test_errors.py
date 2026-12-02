"""errors.py: every failure renders `{ success: false, error, message }` (SYSTEM_DESIGN.md §16)."""

import logging

import httpx
import pytest
from starlette.types import Message, Receive, Scope, Send

from ai_service.api_main import create_app
from ai_service.catalogue.schemas import CatalogueLesson
from ai_service.errors import ErrorCode, UnhandledErrors
from tests.unit.fakes import EmptyCatalogue, make_app_state
from tests.unit.tiny_app import CATALOGUE_DETAIL, CRASH_DETAIL

INTERNAL = {"success": False, "error": "INTERNAL", "message": "Something went wrong"}

STATUS = {
    ErrorCode.AUTH: 401,
    ErrorCode.FORBIDDEN: 403,
    ErrorCode.NOT_FOUND: 404,
    ErrorCode.VALIDATION: 400,
    ErrorCode.LESSON_NOT_READY: 409,
    ErrorCode.CATALOGUE_UNAVAILABLE: 503,
    ErrorCode.INTERNAL: 500,
}


@pytest.mark.parametrize("code", list(ErrorCode))
async def test_an_app_error_answers_its_status_and_the_error_envelope(
    client: httpx.AsyncClient, code: ErrorCode
) -> None:
    response = await client.get(f"/errors/{code}")
    assert response.status_code == STATUS[code]
    assert response.json() == {"success": False, "error": code.value, "message": f"{code} on purpose"}


async def test_request_validation_is_400_and_names_the_field(client: httpx.AsyncClient) -> None:
    response = await client.get("/lessons/vid-1", params={"limit": 0})
    assert response.status_code == 400
    body = response.json()
    assert (body["success"], body["error"]) == (False, "VALIDATION")
    assert body["message"].startswith("limit: ")


@pytest.mark.parametrize("video_id", ["not.an.id", "a" * 65, "vid%201"])
async def test_a_lesson_id_outside_the_id_pattern_is_400(client: httpx.AsyncClient, video_id: str) -> None:
    response = await client.get(f"/lessons/{video_id}")
    assert response.status_code == 400
    assert response.json()["message"].startswith("video_id: ")


async def test_an_unknown_route_is_404_not_found(client: httpx.AsyncClient) -> None:
    response = await client.get("/nowhere")
    assert response.status_code == 404
    assert response.json() == {"success": False, "error": "NOT_FOUND", "message": "Not Found"}


async def test_another_http_error_keeps_its_status_inside_the_envelope(client: httpx.AsyncClient) -> None:
    response = await client.post("/context")
    assert response.status_code == 405
    assert response.json() == {"success": False, "error": "VALIDATION", "message": "Method Not Allowed"}


async def test_a_catalogue_outage_is_503_without_its_detail(client: httpx.AsyncClient) -> None:
    response = await client.get("/catalogue-down")
    assert response.status_code == 503
    assert response.json() == {
        "success": False,
        "error": "CATALOGUE_UNAVAILABLE",
        "message": "Course data is unavailable right now. Please try again.",
    }
    assert CATALOGUE_DETAIL not in response.text


async def test_an_unhandled_error_is_500_internal_and_logged_not_leaked(
    client: httpx.AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.ERROR, logger="ai_service.errors"):
        response = await client.get("/crash")
    assert response.status_code == 500
    assert response.json() == INTERNAL
    assert CRASH_DETAIL not in response.text
    assert CRASH_DETAIL in caplog.text


TRANSCRIPT = "/api/v1/ai/lessons/vid-1/transcript"


class CrashingCatalogue(EmptyCatalogue):
    async def get_lesson(self, video_id: str) -> CatalogueLesson | None:
        raise RuntimeError(CRASH_DETAIL)


async def test_the_service_app_sends_its_500_with_cors_headers_the_browser_can_read() -> None:
    state = make_app_state(catalogue=CrashingCatalogue())
    transport = httpx.ASGITransport(app=create_app(state.settings, state), raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://ai.test") as client:
        allowed = await client.get(TRANSCRIPT, headers={"Origin": "http://localhost:3000"})
        foreign = await client.get(TRANSCRIPT, headers={"Origin": "http://evil.test"})

    assert (allowed.status_code, allowed.json()) == (500, INTERNAL)
    assert allowed.headers["access-control-allow-origin"] == "http://localhost:3000"
    assert allowed.headers["access-control-allow-credentials"] == "true"
    assert (foreign.status_code, foreign.json()) == (500, INTERNAL)
    assert "access-control-allow-origin" not in foreign.headers


async def disconnected() -> Message:
    return {"type": "http.disconnect"}


async def test_a_crash_after_the_response_started_is_reraised_not_answered_twice(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def streams_then_crashes(scope: Scope, receive: Receive, send: Send) -> None:
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"partial", "more_body": True})
        raise RuntimeError(CRASH_DETAIL)

    sent: list[Message] = []

    async def send(message: Message) -> None:
        sent.append(message)

    scope: Scope = {"type": "http", "method": "GET", "path": "/stream", "headers": []}
    with caplog.at_level(logging.ERROR, logger="ai_service.errors"), pytest.raises(RuntimeError):
        await UnhandledErrors(streams_then_crashes)(scope, disconnected, send)
    assert [message["type"] for message in sent] == ["http.response.start", "http.response.body"]
    assert CRASH_DETAIL in caplog.text
