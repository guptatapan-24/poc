"""Audit trail: an append-only record of who did what to which entity, tied to the correlation id."""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AuditLog


def audit(session: AsyncSession, *, actor: str, actor_type: str, action: str, entity_type: str, entity_id: str,
          correlation_id: str | None = None, **details: Any) -> AuditLog:
    entry = AuditLog(actor=actor, actor_type=actor_type, action=action, entity_type=entity_type, entity_id=entity_id,
                     correlation_id=correlation_id, details=details)
    session.add(entry)
    return entry
