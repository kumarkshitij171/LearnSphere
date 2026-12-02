from sqlalchemy.exc import DBAPIError, DisconnectionError, InterfaceError, OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeout
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from ai_service.config import Settings
from ai_service.db.models import SCHEMA

SessionFactory = async_sessionmaker[AsyncSession]


def is_connection_error(exc: BaseException) -> bool:
    """Postgres could not be reached, so the same write may succeed later. Anything else (a value out of
    range, a constraint) fails the same way every time."""
    if isinstance(exc, OSError | OperationalError | InterfaceError | DisconnectionError | PoolTimeout):
        return True
    return isinstance(exc, DBAPIError) and exc.connection_invalidated


def create_engine(database_url: str, *, pool_size: int = 5) -> AsyncEngine:
    return create_async_engine(
        database_url,
        pool_size=pool_size,
        max_overflow=pool_size,
        pool_pre_ping=True,
        connect_args={"server_settings": {"search_path": SCHEMA, "application_name": "ai-service"}},
    )


def engine_from_settings(settings: Settings) -> AsyncEngine:
    return create_engine(settings.database_url)


def session_factory(engine: AsyncEngine) -> SessionFactory:
    return async_sessionmaker(engine, expire_on_commit=False)
