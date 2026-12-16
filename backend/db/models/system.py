"""Audit log (append-only) and the transactional outbox."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import ForeignKey, Index, Integer, String, Text, Uuid, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from backend.core.clock import utcnow
from backend.db.base import Model, enum_check
from backend.domain.enums import ActorType, OutboxStatus


class AuditEvent(Model):
    """Who did what to which object. Never stores secrets or full payloads."""

    __tablename__ = "audit_events"
    __table_args__ = (
        enum_check("actor_type", ActorType),
        Index("ix_audit_events_target", "target_type", "target_id"),
        Index("ix_audit_events_created_at", "created_at"),
    )

    actor_type: Mapped[str] = mapped_column(String(16))
    # RESTRICT, not SET NULL: nulling would be an UPDATE, which the append-only trigger
    # rejects. Users are deactivated (`is_active`), never deleted, once they have history.
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), index=True
    )
    action: Mapped[str] = mapped_column(String(64))
    target_type: Mapped[str | None] = mapped_column(String(64))
    target_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True))
    summary: Mapped[str | None] = mapped_column(Text)
    correlation_id: Mapped[str | None] = mapped_column(String(64))


class OutboxEvent(Model):
    """Written in the same transaction as the state change that needs async work."""

    __tablename__ = "outbox_events"
    __table_args__ = (
        enum_check("status", OutboxStatus),
        Index(
            "ix_outbox_events_pending",
            "available_at",
            postgresql_where=text("status = 'pending'"),
        ),
    )

    topic: Mapped[str] = mapped_column(String(128))
    payload: Mapped[dict[str, Any]] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'::jsonb")
    )
    status: Mapped[str] = mapped_column(String(16), default=OutboxStatus.PENDING.value)
    available_at: Mapped[datetime] = mapped_column(default=utcnow, server_default=func.now())
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    dispatched_at: Mapped[datetime | None]
    consumed_at: Mapped[datetime | None]
    last_error: Mapped[str | None] = mapped_column(Text)
    correlation_id: Mapped[str | None] = mapped_column(String(64))
