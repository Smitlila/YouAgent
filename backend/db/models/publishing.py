"""Approvals bound to exact hashes, publish jobs and analytics snapshots."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import ForeignKey, Index, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from backend.db.base import Model, enum_check
from backend.domain.enums import (
    AnalyticsWindow,
    ApprovalStatus,
    DataSource,
    PrivacyStatus,
    PublishStatus,
)


class Approval(Model):
    __tablename__ = "approvals"
    __table_args__ = (
        enum_check("status", ApprovalStatus),
        enum_check("privacy_status", PrivacyStatus),
        Index(
            "uq_approvals_active_render",
            "render_id",
            unique=True,
            postgresql_where=text("status = 'active'"),
        ),
    )

    render_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("renders.id", ondelete="RESTRICT"), index=True
    )
    channel_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("channels.id", ondelete="RESTRICT"), index=True
    )
    render_sha256: Mapped[str] = mapped_column(String(64))
    metadata_sha256: Mapped[str] = mapped_column(String(64))
    publish_metadata_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("publish_metadata.id", ondelete="RESTRICT"), index=True
    )
    publish_metadata: Mapped[dict[str, Any]] = mapped_column("metadata", JSONB)
    privacy_status: Mapped[str] = mapped_column(String(16), default=PrivacyStatus.PRIVATE.value)
    scheduled_at: Mapped[datetime | None]
    approver_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), index=True
    )
    approved_at: Mapped[datetime]
    status: Mapped[str] = mapped_column(String(16), default=ApprovalStatus.ACTIVE.value)
    invalidated_at: Mapped[datetime | None]
    invalidated_reason: Mapped[str | None] = mapped_column(Text)


class PublishJob(Model):
    __tablename__ = "publish_jobs"
    __table_args__ = (enum_check("status", PublishStatus),)

    # One approval can produce at most one publish job: duplicate requests cannot upload twice.
    approval_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("approvals.id", ondelete="RESTRICT"), unique=True
    )
    channel_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("channels.id", ondelete="RESTRICT"), index=True
    )
    status: Mapped[str] = mapped_column(String(16), default=PublishStatus.PENDING.value, index=True)
    idempotency_key: Mapped[str] = mapped_column(String(128), unique=True)
    upload_session_uri: Mapped[str | None] = mapped_column(Text)
    youtube_video_id: Mapped[str | None] = mapped_column(String(32), unique=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(Text)
    scheduled_at: Mapped[datetime | None] = mapped_column(index=True)
    started_at: Mapped[datetime | None]
    completed_at: Mapped[datetime | None]


class AnalyticsSnapshot(Model):
    __tablename__ = "analytics_snapshots"
    __table_args__ = (
        UniqueConstraint("publish_job_id", "metric_window", "source"),
        enum_check("metric_window", AnalyticsWindow),
        enum_check("source", DataSource),
    )

    publish_job_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("publish_jobs.id", ondelete="CASCADE")
    )
    metric_window: Mapped[str] = mapped_column(String(8))
    metrics: Mapped[dict[str, Any]] = mapped_column(JSONB)
    source: Mapped[str] = mapped_column(String(16))
    fetched_at: Mapped[datetime]
