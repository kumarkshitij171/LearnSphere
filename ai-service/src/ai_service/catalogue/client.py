from typing import Any, Protocol
from urllib.parse import quote

import httpx
from pydantic import BaseModel, ValidationError

from ai_service.catalogue.schemas import CatalogueCourse, CatalogueLesson, LessonPage
from ai_service.config import Settings

INTERNAL_PREFIX = "/api/v1/internal"
PAGE_SIZE = 500


class CatalogueUnavailable(Exception):
    """The backend's internal API could not answer, so access cannot be decided: callers fail closed."""


class Catalogue(Protocol):
    async def get_lesson(self, video_id: str) -> CatalogueLesson | None: ...

    async def list_ready_lessons(self, cursor: str | None = None, limit: int = PAGE_SIZE) -> LessonPage: ...

    async def get_course(self, course_id: str) -> CatalogueCourse | None: ...

    async def is_enrolled(self, user_id: str, course_id: str) -> bool: ...


class CatalogueClient:
    """The backend's `/api/v1/internal` routes: the only way this service learns about courses and lessons."""

    def __init__(self, http: httpx.AsyncClient) -> None:
        self._http = http

    @classmethod
    def from_settings(cls, settings: Settings) -> "CatalogueClient":
        return cls(
            httpx.AsyncClient(
                base_url=settings.catalogue_base_url,
                timeout=settings.catalogue_timeout_seconds,
                headers={"X-Internal-Api-Key": settings.internal_api_key.get_secret_value()},
            )
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def get_lesson(self, video_id: str) -> CatalogueLesson | None:
        body = await self._get(f"{INTERNAL_PREFIX}/lessons/{_segment(video_id)}")
        return None if body is None else _parse(CatalogueLesson, body.get("lesson"))

    async def list_ready_lessons(self, cursor: str | None = None, limit: int = PAGE_SIZE) -> LessonPage:
        params = {"status": "READY", "limit": str(limit)}
        if cursor:
            params["cursor"] = cursor
        body = await self._get(f"{INTERNAL_PREFIX}/lessons", params)
        if body is None:
            raise CatalogueUnavailable("the lesson list answered 404")
        return _parse(LessonPage, body)

    async def get_course(self, course_id: str) -> CatalogueCourse | None:
        body = await self._get(f"{INTERNAL_PREFIX}/courses/{_segment(course_id)}")
        return None if body is None else _parse(CatalogueCourse, body.get("course"))

    async def is_enrolled(self, user_id: str, course_id: str) -> bool:
        body = await self._get(f"{INTERNAL_PREFIX}/enrollments/{_segment(user_id)}/{_segment(course_id)}")
        return body is not None and body.get("enrolled") is True

    async def _get(self, path: str, params: dict[str, str] | None = None) -> dict[str, Any] | None:
        try:
            response = await self._http.get(path, params=params)
        except httpx.HTTPError as exc:
            raise CatalogueUnavailable(f"GET {path} failed: {exc.__class__.__name__}") from exc
        if response.status_code == 404:
            return None
        if response.status_code != 200:
            raise CatalogueUnavailable(f"GET {path} answered {response.status_code}")
        try:
            body = response.json()
        except ValueError as exc:
            raise CatalogueUnavailable(f"GET {path} returned invalid JSON") from exc
        if not isinstance(body, dict):
            raise CatalogueUnavailable(f"GET {path} returned {type(body).__name__}, not an object")
        return body


def _segment(value: str) -> str:
    # quote() leaves "." alone, and a "." or ".." segment would be resolved as a path step
    return quote(value, safe="").replace(".", "%2E")


def _parse[ModelT: BaseModel](model: type[ModelT], data: object) -> ModelT:
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        raise CatalogueUnavailable(f"the catalogue's {model.__name__} no longer matches: {exc}") from exc
