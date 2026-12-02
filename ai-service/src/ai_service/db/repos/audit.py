from enum import StrEnum
from typing import Any

from sqlalchemy import insert
from sqlalchemy.ext.asyncio import AsyncSession

from ai_service.auth.context import User
from ai_service.db.models import AuditEvent


class AuditAction(StrEnum):
    LESSON_REPROCESS = "LESSON_REPROCESS"
    RECONCILE = "RECONCILE"


async def record(
    session: AsyncSession,
    *,
    tenant_id: str,
    actor: User,
    action: AuditAction,
    entity_type: str,
    entity_id: str,
    before: dict[str, Any] | None,
    after: dict[str, Any] | None,
) -> None:
    """Who did what to which row, from what to what. Ids only: no names, emails or secrets."""
    await session.execute(
        insert(AuditEvent).values(
            tenant_id=tenant_id,
            actor_id=actor.id,
            actor_role=actor.role,
            action=action,
            entity_type=entity_type,
            entity_id=entity_id,
            before=before,
            after=after,
        )
    )
