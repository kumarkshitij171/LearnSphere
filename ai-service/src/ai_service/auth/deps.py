"""FastAPI dependencies for who is calling. Tokens are read here and nowhere else."""

from typing import Annotated

from fastapi import Depends, Request

from ai_service.api.deps import State
from ai_service.auth.context import AuthedContext, RequestContext, User
from ai_service.errors import AppError, ErrorCode

TENANT_HEADER = "x-tenant-id"


def _tenant(request: Request, served: str) -> str:
    # The backend's catalogue has no tenants, so it cannot vouch for a lesson under any other one,
    # and every made-up tenant would queue its own transcription of the same lesson.
    tenant = request.headers.get(TENANT_HEADER)
    if tenant is not None and tenant != served:
        raise AppError(ErrorCode.VALIDATION, "X-Tenant-Id names a tenant this service does not serve")
    return served


def _token(request: Request, cookie_name: str) -> str | None:
    """The Bearer header first, then the access-token cookie (SYSTEM_DESIGN.md §11.1)."""
    header = request.headers.get("authorization")
    if header is not None:
        scheme, _, token = header.partition(" ")
        if scheme.lower() != "bearer" or not token.strip():
            raise AppError(ErrorCode.AUTH, "The Authorization header must be 'Bearer <token>'")
        return token.strip()
    return request.cookies.get(cookie_name) or None


async def optional_context(request: Request, state: State) -> RequestContext:
    """No token is anonymous; a bad or expired one is 401, so the browser refreshes (as optionalAuth)."""
    tenant = _tenant(request, state.settings.default_tenant)
    token = _token(request, state.settings.access_token_cookie)
    if token is None:
        return RequestContext(tenant, None)
    claims = state.verifier.verify(token)
    if claims is None:
        raise AppError(ErrorCode.AUTH, "Your session has expired. Please sign in again.")
    return RequestContext(tenant, User(claims.user_id, claims.role, claims.name))


async def user_context(context: Annotated[RequestContext, Depends(optional_context)]) -> AuthedContext:
    if context.user is None:
        raise AppError(ErrorCode.AUTH, "Please sign in.")
    return AuthedContext(context.tenant_id, context.user)


async def admin_context(context: Annotated[AuthedContext, Depends(user_context)]) -> AuthedContext:
    if not context.user.is_admin:
        raise AppError(ErrorCode.FORBIDDEN, "Only an admin can do this.")
    return context


OptionalContext = Annotated[RequestContext, Depends(optional_context)]
UserContext = Annotated[AuthedContext, Depends(user_context)]
AdminContext = Annotated[AuthedContext, Depends(admin_context)]
