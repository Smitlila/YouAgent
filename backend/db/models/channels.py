"""Channels and their explicit preference profiles (spec §02, §07)."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import (
    ARRAY,
    BigInteger,
    Boolean,
    CheckConstraint,
    ForeignKey,
    Integer,
    LargeBinary,
    String,
    Text,
    false,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from backend.db.base import Model, enum_check, non_negative
from backend.domain.enums import ConnectionStatus


class Channel(Model):
    __tablename__ = "channels"
    __table_args__ = (enum_check("connection_status", ConnectionStatus),)

    owner_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), index=True
    )
    name: Mapped[str] = mapped_column(String(120))
    youtube_channel_id: Mapped[str | None] = mapped_column(String(64), unique=True)
    connection_status: Mapped[str] = mapped_column(
        String(16), default=ConnectionStatus.NOT_CONNECTED.value
    )
    # AES-256-GCM ciphertext of the OAuth refresh token (implemented in M6, D-013).
    oauth_token_encrypted: Mapped[bytes | None] = mapped_column(LargeBinary)
    oauth_scopes: Mapped[list[str]] = mapped_column(
        ARRAY(Text), default=list, server_default=text("'{}'")
    )
    public_publishing_enabled: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false()
    )
    planner_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())


class ChannelProfile(Model):
    """Explicit owner preferences. Inferred suggestions live in `memories` (D-016)."""

    __tablename__ = "channel_profiles"
    __table_args__ = (
        CheckConstraint("revision >= 1", name="revision_positive"),
        CheckConstraint("target_seconds BETWEEN 15 AND 180", name="target_seconds_range"),
        CheckConstraint("frequency_per_day BETWEEN 0 AND 10", name="frequency_range"),
        non_negative("monthly_budget_micro_usd"),
        non_negative("per_run_budget_micro_usd"),
    )

    channel_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("channels.id", ondelete="CASCADE"), unique=True
    )
    revision: Mapped[int] = mapped_column(Integer, default=1)
    niche: Mapped[str | None] = mapped_column(String(200))  # never assumed (spec §01)
    audience: Mapped[str | None] = mapped_column(Text)
    language: Mapped[str] = mapped_column(String(16), default="en")
    tone: Mapped[str | None] = mapped_column(String(200))
    visual_identity: Mapped[dict[str, Any]] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'::jsonb")
    )
    voice: Mapped[dict[str, Any]] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'::jsonb")
    )
    target_seconds: Mapped[int] = mapped_column(Integer, default=45)
    frequency_per_day: Mapped[int] = mapped_column(Integer, default=2)
    timezone: Mapped[str] = mapped_column(String(64), default="UTC")
    prohibited_topics: Mapped[list[str]] = mapped_column(
        ARRAY(Text), default=list, server_default=text("'{}'")
    )
    approval_policy: Mapped[dict[str, Any]] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'::jsonb")
    )
    monthly_budget_micro_usd: Mapped[int] = mapped_column(BigInteger, default=150_000_000)
    per_run_budget_micro_usd: Mapped[int] = mapped_column(BigInteger, default=5_000_000)
