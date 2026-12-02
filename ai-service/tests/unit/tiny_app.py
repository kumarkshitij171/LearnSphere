"""A tiny FastAPI app with the service's error handlers and auth dependencies, and routes that use them."""

from dataclasses import asdict
from typing import Annotated

from fastapi import FastAPI, Query

from ai_service.api.deps import VideoId
from ai_service.auth.deps import AdminContext, OptionalContext, UserContext
from ai_service.catalogue.client import CatalogueUnavailable
from ai_service.errors import AppError, ErrorCode, install_error_handlers
from ai_service.state import AppState
from tests.unit.fakes import make_app_state

CRASH_DETAIL = "postgres password is hunter2"
CATALOGUE_DETAIL = "GET /api/v1/internal/lessons/vid-1 answered 502"


def build_app(state: AppState | None = None) -> FastAPI:
    app = FastAPI()
    install_error_handlers(app)
    app.state.ai = state if state is not None else make_app_state()

    @app.get("/context")
    async def context(ctx: OptionalContext) -> dict[str, object]:
        return {"tenant": ctx.tenant_id, "user": None if ctx.user is None else asdict(ctx.user)}

    @app.get("/me")
    async def me(ctx: UserContext) -> dict[str, str]:
        return {"tenant": ctx.tenant_id, "id": ctx.user.id}

    @app.get("/admin")
    async def admin(ctx: AdminContext) -> dict[str, str]:
        return {"id": ctx.user.id}

    @app.get("/errors/{code}")
    async def app_error(code: ErrorCode) -> None:
        raise AppError(code, f"{code} on purpose")

    @app.get("/catalogue-down")
    async def catalogue_down() -> None:
        raise CatalogueUnavailable(CATALOGUE_DETAIL)

    @app.get("/crash")
    async def crash() -> None:
        raise RuntimeError(CRASH_DETAIL)

    @app.get("/lessons/{video_id}")
    async def lesson(video_id: VideoId, limit: Annotated[int, Query(ge=1, le=100)] = 10) -> dict[str, object]:
        return {"videoId": video_id, "limit": limit}

    return app
