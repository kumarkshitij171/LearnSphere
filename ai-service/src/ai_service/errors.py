import logging
from enum import StrEnum

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from ai_service.catalogue.client import CatalogueUnavailable

log = logging.getLogger(__name__)


class ErrorCode(StrEnum):
    AUTH = "AUTH"
    FORBIDDEN = "FORBIDDEN"
    NOT_FOUND = "NOT_FOUND"
    VALIDATION = "VALIDATION"
    LESSON_NOT_READY = "LESSON_NOT_READY"
    CATALOGUE_UNAVAILABLE = "CATALOGUE_UNAVAILABLE"
    INTERNAL = "INTERNAL"


_STATUS: dict[ErrorCode, int] = {
    ErrorCode.AUTH: 401,
    ErrorCode.FORBIDDEN: 403,
    ErrorCode.NOT_FOUND: 404,
    ErrorCode.VALIDATION: 400,
    ErrorCode.LESSON_NOT_READY: 409,
    ErrorCode.CATALOGUE_UNAVAILABLE: 503,
    ErrorCode.INTERNAL: 500,
}


class AppError(Exception):
    """An error the client is told about, as `{ success: false, error, message }` (SYSTEM_DESIGN.md §16)."""

    def __init__(self, code: ErrorCode, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message

    @property
    def status(self) -> int:
        return _STATUS[self.code]


def error_body(code: ErrorCode, message: str) -> dict[str, object]:
    return {"success": False, "error": code.value, "message": message}


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def _app_error(_: Request, exc: AppError) -> JSONResponse:
        return JSONResponse(error_body(exc.code, exc.message), status_code=exc.status)

    @app.exception_handler(CatalogueUnavailable)
    async def _catalogue(_: Request, exc: CatalogueUnavailable) -> JSONResponse:
        log.warning("Catalogue unavailable: %s", exc)
        message = "Course data is unavailable right now. Please try again."
        return JSONResponse(error_body(ErrorCode.CATALOGUE_UNAVAILABLE, message), status_code=503)

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, exc: RequestValidationError) -> JSONResponse:
        problems = []
        for err in exc.errors():
            where = ".".join(str(part) for part in err.get("loc", ())[1:]) or "request"
            problems.append(f"{where}: {err.get('msg', 'is not valid')}")
        return JSONResponse(error_body(ErrorCode.VALIDATION, "; ".join(problems)), status_code=400)

    @app.exception_handler(StarletteHTTPException)
    async def _http(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        if exc.status_code == 404:
            code = ErrorCode.NOT_FOUND
        elif exc.status_code < 500:
            code = ErrorCode.VALIDATION
        else:
            code = ErrorCode.INTERNAL
        return JSONResponse(error_body(code, str(exc.detail)), status_code=exc.status_code)

    # Add before CORSMiddleware, so CORS wraps it and the browser can read the 500.
    app.add_middleware(UnhandledErrors)


class UnhandledErrors:
    """Renders an unexpected error as the usual 500 body. Starlette's own last-resort handler runs
    outside every middleware, CORS included, so a browser would see only a network error."""

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        started = False

        async def tracked(message: Message) -> None:
            nonlocal started
            started = started or message["type"] == "http.response.start"
            await send(message)

        try:
            await self._app(scope, receive, tracked)
        except Exception:
            log.exception("Unhandled error on %s %s", scope.get("method"), scope.get("path"))
            if started:
                raise
            body = error_body(ErrorCode.INTERNAL, "Something went wrong")
            await JSONResponse(body, status_code=500)(scope, receive, send)
