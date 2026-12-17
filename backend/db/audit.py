"""Audit log writer: who did what to which object (never payloads or secrets)."""

from __future__ import annotations

import uuid

from sqlalchemy.orm import Session

from backend.core.correlation import get_correlation_id
from backend.db.models import AuditEvent
from backend.domain.enums import ActorType


def record_audit(
    session: Session,
    *,
    actor_id: uuid.UUID,
    action: str,
    target_type: str,
    target_id: uuid.UUID,
    summary: str = "",
) -> None:
    """Stage an audit entry for an owner action in the caller's transaction."""
    session.add(
        AuditEvent(
            actor_type=ActorType.USER.value,
            actor_user_id=actor_id,
            action=action,
            target_type=target_type,
            target_id=target_id,
            summary=summary[:300] or None,
            correlation_id=get_correlation_id(),
        )
    )
