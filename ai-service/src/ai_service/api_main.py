"""The `ai-api` process: REST for captions, Studio status and the admin console."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import uvicorn
from fastapi import APIRouter, FastAPI
from fastapi.middleware.cors import CORSMiddleware

from ai_service import __version__
from ai_service.api import admin, health, instructor, lessons
from ai_service.auth.jwt import AccessTokenVerifier
from ai_service.catalogue.access import AccessChecker
from ai_service.catalogue.client import CatalogueClient
from ai_service.config import Settings, get_settings
from ai_service.db.engine import engine_from_settings, session_factory
from ai_service.errors import install_error_handlers
from ai_service.log import setup_logging
from ai_service.state import AppState

API_PREFIX = "/api/v1/ai"

log = logging.getLogger(__name__)


def create_app(settings: Settings, state: AppState | None = None) -> FastAPI:
    """The FastAPI app. A test passes its own `state`; otherwise startup builds it from `settings`."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if state is not None:
            yield
            return
        engine = engine_from_settings(settings)
        catalogue = CatalogueClient.from_settings(settings)
        app.state.ai = AppState(
            settings=settings,
            verifier=AccessTokenVerifier(settings.access_token_secret.get_secret_value()),
            catalogue=catalogue,
            access=AccessChecker(catalogue),
            sessions=session_factory(engine),
        )
        log.info("ai-api %s listening on %s:%d", __version__, settings.host, settings.port)
        try:
            yield
        finally:
            await catalogue.aclose()
            await engine.dispose()

    app = FastAPI(
        title="LearnSphere AI service",
        version=__version__,
        lifespan=lifespan,
        docs_url=f"{API_PREFIX}/docs",
        openapi_url=f"{API_PREFIX}/openapi.json",
        redoc_url=None,
    )
    if state is not None:
        app.state.ai = state
    # The last middleware added runs first: CORS must wrap the error renderer.
    install_error_handlers(app)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type", "X-Tenant-Id"],
    )

    api = APIRouter(prefix=API_PREFIX)
    for module in (health, lessons, instructor, admin):
        api.include_router(module.router)
    app.include_router(api)
    return app


def run() -> None:
    settings = get_settings()
    setup_logging(settings.log_level)
    uvicorn.run(
        create_app(settings),
        host=settings.host,
        port=settings.port,
        log_level=settings.log_level.lower(),
        access_log=False,
    )
