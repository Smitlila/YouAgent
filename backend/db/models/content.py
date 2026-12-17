"""Briefs, research (topics, sources, claims) and versioned scripts/storyboards/scenes."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    ARRAY,
    BigInteger,
    Boolean,
    CheckConstraint,
    Computed,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column

from backend.db.base import Model, enum_check, non_negative, unit_interval
from backend.domain.enums import (
    ClaimStatus,
    ContentAuthor,
    SceneAssetType,
    TopicOrigin,
    TopicStatus,
)

_EMPTY_UUID_ARRAY = text("'{}'::uuid[]")


class Brief(Model):
    """Validated production brief (spec §05). One brief creates `count` workflow runs."""

    __tablename__ = "briefs"
    __table_args__ = (
        CheckConstraint("count BETWEEN 1 AND 10", name="count_range"),
        CheckConstraint("target_seconds BETWEEN 15 AND 180", name="target_seconds_range"),
        CheckConstraint(
            "budget_limit_micro_usd IS NULL OR budget_limit_micro_usd >= 0",
            name="budget_limit_non_negative",
        ),
    )

    channel_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("channels.id", ondelete="RESTRICT"), index=True
    )
    created_by_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), index=True
    )
    prompt: Mapped[str] = mapped_column(Text)
    niche: Mapped[str | None] = mapped_column(String(200))
    language: Mapped[str] = mapped_column(String(16))
    target_seconds: Mapped[int] = mapped_column(Integer)
    count: Mapped[int] = mapped_column(Integer, default=1)
    style: Mapped[str | None] = mapped_column(String(200))
    budget_limit_micro_usd: Mapped[int | None] = mapped_column(BigInteger)
    deadline: Mapped[datetime | None]
    approval_policy: Mapped[dict[str, Any]] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'::jsonb")
    )
    schema_version: Mapped[int] = mapped_column(Integer, default=1)
    idempotency_key: Mapped[str | None] = mapped_column(String(128), unique=True)


class Topic(Model):
    __tablename__ = "topics"
    __table_args__ = (
        enum_check("status", TopicStatus),
        enum_check("origin", TopicOrigin),
        unit_interval("relevance"),
        unit_interval("freshness"),
        unit_interval("evidence"),
        unit_interval("originality"),
    )

    channel_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("channels.id", ondelete="CASCADE"), index=True
    )
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("workflow_runs.id", ondelete="SET NULL"), index=True
    )
    title: Mapped[str] = mapped_column(String(300))
    normalized_title: Mapped[str] = mapped_column(String(300), index=True)
    relevance: Mapped[float | None] = mapped_column(Float)
    freshness: Mapped[float | None] = mapped_column(Float)
    evidence: Mapped[float | None] = mapped_column(Float)
    originality: Mapped[float | None] = mapped_column(Float)
    est_cost_micro_usd: Mapped[int | None] = mapped_column(BigInteger)
    rationale: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), default=TopicStatus.SUGGESTED.value)
    origin: Mapped[str] = mapped_column(String(16), default=TopicOrigin.STRATEGY.value)


class Source(Model):
    __tablename__ = "sources"
    __table_args__ = (UniqueConstraint("run_id", "url"),)

    run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workflow_runs.id", ondelete="CASCADE"), index=True
    )
    url: Mapped[str] = mapped_column(Text)
    title: Mapped[str | None] = mapped_column(Text)
    publisher: Mapped[str | None] = mapped_column(String(200))
    retrieved_at: Mapped[datetime]
    content_sha256: Mapped[str | None] = mapped_column(String(64))
    license_note: Mapped[str | None] = mapped_column(Text)
    provider: Mapped[str] = mapped_column(String(64))


class Claim(Model):
    __tablename__ = "claims"
    __table_args__ = (enum_check("status", ClaimStatus), unit_interval("confidence"))

    run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workflow_runs.id", ondelete="CASCADE"), index=True
    )
    text: Mapped[str] = mapped_column(Text)
    confidence: Mapped[float | None] = mapped_column(Float)
    status: Mapped[str] = mapped_column(String(16))
    uncertainty_note: Mapped[str | None] = mapped_column(Text)


class ClaimSource(Model):
    """Evidence link between a claim and a source (integrity instead of loose arrays)."""

    __tablename__ = "claim_sources"
    __table_args__ = (UniqueConstraint("claim_id", "source_id"),)

    claim_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("claims.id", ondelete="CASCADE"))
    source_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("sources.id", ondelete="CASCADE"), index=True
    )
    evidence_quote: Mapped[str | None] = mapped_column(Text)


class Script(Model):
    """Immutable script revision (D-006): edits create a new row."""

    __tablename__ = "scripts"
    __table_args__ = (
        UniqueConstraint("run_id", "revision"),
        CheckConstraint("revision >= 1", name="revision_positive"),
        enum_check("author", ContentAuthor),
        Index("ix_scripts_tsv", "tsv", postgresql_using="gin"),
    )

    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workflow_runs.id", ondelete="CASCADE"))
    revision: Mapped[int] = mapped_column(Integer)
    parent_revision: Mapped[int | None] = mapped_column(Integer)
    hook: Mapped[str] = mapped_column(Text)
    body: Mapped[str] = mapped_column(Text)
    payoff: Mapped[str] = mapped_column(Text)
    claim_ids: Mapped[list[uuid.UUID]] = mapped_column(
        ARRAY(Uuid(as_uuid=True)), default=list, server_default=_EMPTY_UUID_ARRAY
    )
    est_seconds: Mapped[float | None] = mapped_column(Float)
    word_count: Mapped[int | None] = mapped_column(Integer)
    language: Mapped[str] = mapped_column(String(16))
    author: Mapped[str] = mapped_column(String(16), default=ContentAuthor.AGENT.value)
    schema_version: Mapped[int] = mapped_column(Integer, default=1)
    # Derived links, set once by the pipeline: narration is generated in a single pass per
    # script revision, then aligned (D-011). The content columns above never change.
    narration_asset_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("assets.id", ondelete="SET NULL"), index=True
    )
    alignment_asset_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("assets.id", ondelete="SET NULL"), index=True
    )
    tsv: Mapped[str | None] = mapped_column(
        TSVECTOR,
        Computed(
            "to_tsvector('simple', coalesce(hook, '') || ' ' || coalesce(body, '') || ' ' "
            "|| coalesce(payoff, ''))",
            persisted=True,
        ),
    )


class Storyboard(Model):
    """Immutable storyboard revision; scenes belong to exactly one revision."""

    __tablename__ = "storyboards"
    __table_args__ = (
        UniqueConstraint("run_id", "revision"),
        CheckConstraint("revision >= 1", name="revision_positive"),
        enum_check("author", ContentAuthor),
    )

    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workflow_runs.id", ondelete="CASCADE"))
    revision: Mapped[int] = mapped_column(Integer)
    script_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("scripts.id", ondelete="RESTRICT"), index=True
    )
    total_duration_ms: Mapped[int | None] = mapped_column(Integer)
    style: Mapped[dict[str, Any]] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'::jsonb")
    )
    author: Mapped[str] = mapped_column(String(16), default=ContentAuthor.AGENT.value)
    schema_version: Mapped[int] = mapped_column(Integer, default=1)


class Scene(Model):
    __tablename__ = "scenes"
    __table_args__ = (
        UniqueConstraint("storyboard_id", "scene_index"),
        CheckConstraint("scene_index >= 0", name="scene_index_non_negative"),
        CheckConstraint("start_ms >= 0", name="start_ms_non_negative"),
        CheckConstraint("duration_ms > 0", name="duration_ms_positive"),
        enum_check("asset_type", SceneAssetType),
        non_negative("est_cost_micro_usd"),
        non_negative("variant"),
    )

    storyboard_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("storyboards.id", ondelete="CASCADE")
    )
    scene_index: Mapped[int] = mapped_column(Integer)
    start_ms: Mapped[int] = mapped_column(Integer)
    duration_ms: Mapped[int] = mapped_column(Integer)
    narration: Mapped[str] = mapped_column(Text)
    visual_prompt: Mapped[str] = mapped_column(Text)
    asset_type: Mapped[str] = mapped_column(String(32))
    asset_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("assets.id", ondelete="SET NULL"), index=True
    )
    claim_ids: Mapped[list[uuid.UUID]] = mapped_column(
        ARRAY(Uuid(as_uuid=True)), default=list, server_default=_EMPTY_UUID_ARRAY
    )
    motion: Mapped[str | None] = mapped_column(String(32))
    transition: Mapped[str | None] = mapped_column(String(32))
    est_cost_micro_usd: Mapped[int] = mapped_column(BigInteger, default=0)
    # Bumped by per-scene regeneration: a new variant gets a new seed and a new asset.
    variant: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))


class PublishMetadata(Model):
    """Immutable revision of a run's publishing metadata (title, description, tags).

    Approvals bind `sha256`, the hash of the canonical form (D-044); editing any field
    creates a new revision with a new hash, which invalidates the approval.
    """

    __tablename__ = "publish_metadata"
    __table_args__ = (
        UniqueConstraint("run_id", "revision"),
        CheckConstraint("revision >= 1", name="revision_positive"),
        CheckConstraint("char_length(title) BETWEEN 1 AND 100", name="title_length"),
        enum_check("author", ContentAuthor),
    )

    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workflow_runs.id", ondelete="CASCADE"))
    revision: Mapped[int] = mapped_column(Integer)
    parent_revision: Mapped[int | None] = mapped_column(Integer)
    # The script revision this metadata was written for (agent-written metadata is
    # regenerated when the script changes; owner-written metadata is kept).
    script_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("scripts.id", ondelete="RESTRICT"), index=True
    )
    title: Mapped[str] = mapped_column(String(100))
    description: Mapped[str] = mapped_column(Text)
    tags: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list, server_default=text("'{}'"))
    language: Mapped[str] = mapped_column(String(16))
    contains_synthetic_media: Mapped[bool] = mapped_column(Boolean, default=True)
    author: Mapped[str] = mapped_column(String(16), default=ContentAuthor.AGENT.value)
    schema_version: Mapped[int] = mapped_column(Integer, default=1)
    sha256: Mapped[str] = mapped_column(String(64))
