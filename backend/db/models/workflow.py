"""Workflow runs, step attempts and run events (SSE source)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    ForeignKey,
    Identity,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from backend.db.base import Model, enum_check, non_negative
from backend.domain.enums import RunStatus, SpendDecision, StepStatus


class WorkflowRun(Model):
    __tablename__ = "workflow_runs"
    __table_args__ = (
        UniqueConstraint("brief_id", "sequence"),
        CheckConstraint("sequence >= 1", name="sequence_positive"),
        enum_check("status", RunStatus),
        CheckConstraint(
            "spend_estimate_micro_usd IS NULL OR spend_estimate_micro_usd >= 0",
            name="spend_estimate_non_negative",
        ),
        enum_check("spend_decision", SpendDecision),  # NULL passes a CHECK constraint
    )

    brief_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("briefs.id", ondelete="RESTRICT"))
    channel_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("channels.id", ondelete="RESTRICT"), index=True
    )
    sequence: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(32), default=RunStatus.QUEUED.value, index=True)
    current_step: Mapped[str | None] = mapped_column(String(32))
    # Circular references (scripts/storyboards point back at the run) use ALTER.
    current_script_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("scripts.id", ondelete="SET NULL", use_alter=True), index=True
    )
    current_storyboard_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("storyboards.id", ondelete="SET NULL", use_alter=True), index=True
    )
    # The final render under review and the metadata it would be published with (M2b).
    current_render_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("renders.id", ondelete="SET NULL", use_alter=True), index=True
    )
    current_metadata_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("publish_metadata.id", ondelete="SET NULL", use_alter=True), index=True
    )
    idempotency_key: Mapped[str | None] = mapped_column(String(128), unique=True)
    # Failed attempts before this moment do not count towards `workflow_max_step_attempts`.
    last_retry_at: Mapped[datetime | None]
    error_code: Mapped[str | None] = mapped_column(String(64))
    error_message: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]
    canceled_at: Mapped[datetime | None]
    # Spend approval (spec §02/§08): the generation estimate and the owner's decision.
    spend_estimate_micro_usd: Mapped[int | None] = mapped_column(BigInteger)
    spend_decision: Mapped[str | None] = mapped_column(String(16))
    spend_decided_at: Mapped[datetime | None]
    spend_decided_by_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), index=True
    )


class StepAttempt(Model):
    __tablename__ = "step_attempts"
    __table_args__ = (
        UniqueConstraint("run_id", "step", "attempt"),
        CheckConstraint("attempt >= 1", name="attempt_positive"),
        enum_check("status", StepStatus),
        non_negative("cost_micro_usd"),
    )

    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workflow_runs.id", ondelete="CASCADE"))
    step: Mapped[str] = mapped_column(String(32))
    attempt: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16), default=StepStatus.RUNNING.value)
    started_at: Mapped[datetime]
    finished_at: Mapped[datetime | None]
    error_kind: Mapped[str | None] = mapped_column(String(32))
    error_message: Mapped[str | None] = mapped_column(Text)
    provider_job_ids: Mapped[dict[str, Any]] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'::jsonb")
    )
    cost_micro_usd: Mapped[int] = mapped_column(BigInteger, default=0)


class RunEvent(Model):
    """Append-only progress events. `seq` is a global monotonic cursor for SSE.

    Identity values are assigned at INSERT, not at commit, so concurrent writers could
    commit out of order and a resuming SSE reader would skip an event. Writers must
    therefore insert under the transaction-scoped advisory lock `youagent.run_events`
    (DECISIONS D-030), which makes commit order equal `seq` order.
    """

    __tablename__ = "run_events"
    __table_args__ = (Index("ix_run_events_run_id_seq", "run_id", "seq"),)

    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workflow_runs.id", ondelete="CASCADE"))
    seq: Mapped[int] = mapped_column(BigInteger, Identity(always=True), unique=True)
    type: Mapped[str] = mapped_column(String(64))
    data: Mapped[dict[str, Any]] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'::jsonb")
    )
