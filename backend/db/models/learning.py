"""Inferred memory, experiments and owner-reviewed strategy proposals (D-016)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    Computed,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column

from backend.db.base import Model, enum_check, unit_interval
from backend.domain.enums import ExperimentStatus, MemoryKind, ProposalStatus

_EMPTY_JSON = text("'{}'::jsonb")


class Memory(Model):
    __tablename__ = "memories"
    __table_args__ = (
        enum_check("kind", MemoryKind),
        unit_interval("confidence"),
        Index("ix_memories_tsv", "tsv", postgresql_using="gin"),
        Index(
            "ix_memories_channel_kind_live",
            "channel_id",
            "kind",
            postgresql_where=text("deleted_at IS NULL"),
        ),
    )

    channel_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("channels.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(32))
    content: Mapped[str] = mapped_column(Text)
    data: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default=_EMPTY_JSON)
    source: Mapped[str] = mapped_column(String(64))
    confidence: Mapped[float | None] = mapped_column(Float)
    provenance: Mapped[dict[str, Any]] = mapped_column(
        JSONB, default=dict, server_default=_EMPTY_JSON
    )
    deleted_at: Mapped[datetime | None]
    tsv: Mapped[str | None] = mapped_column(
        TSVECTOR, Computed("to_tsvector('simple', coalesce(content, ''))", persisted=True)
    )


class Experiment(Model):
    """One major variable per experiment (spec §07)."""

    __tablename__ = "experiments"
    __table_args__ = (
        enum_check("status", ExperimentStatus),
        CheckConstraint("min_samples >= 1", name="min_samples_positive"),
    )

    channel_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("channels.id", ondelete="CASCADE"), index=True
    )
    hypothesis: Mapped[str] = mapped_column(Text)
    variable: Mapped[str] = mapped_column(String(64))
    variants: Mapped[dict[str, Any]] = mapped_column(JSONB)
    min_samples: Mapped[int] = mapped_column(Integer, default=6)
    status: Mapped[str] = mapped_column(String(16), default=ExperimentStatus.DRAFT.value)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    started_at: Mapped[datetime | None]
    ended_at: Mapped[datetime | None]


class ExperimentAssignment(Model):
    __tablename__ = "experiment_assignments"
    __table_args__ = (UniqueConstraint("experiment_id", "run_id"),)

    experiment_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("experiments.id", ondelete="CASCADE")
    )
    run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workflow_runs.id", ondelete="CASCADE"), index=True
    )
    variant: Mapped[str] = mapped_column(String(64))


class StrategyProposal(Model):
    """Learning output. Never changes budget, publishing policy or prohibited topics."""

    __tablename__ = "strategy_proposals"
    __table_args__ = (enum_check("status", ProposalStatus),)

    channel_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("channels.id", ondelete="CASCADE"), index=True
    )
    title: Mapped[str] = mapped_column(String(200))
    proposal: Mapped[dict[str, Any]] = mapped_column(JSONB)
    evidence: Mapped[dict[str, Any]] = mapped_column(
        JSONB, default=dict, server_default=_EMPTY_JSON
    )
    status: Mapped[str] = mapped_column(String(16), default=ProposalStatus.PENDING.value)
    decided_by_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    decided_at: Mapped[datetime | None]
    decision_note: Mapped[str | None] = mapped_column(Text)
