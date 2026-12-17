"""Assets (with provenance and licensing) and renders."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import BigInteger, ForeignKey, Index, Integer, String, Text, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from backend.db.base import Model, enum_check, non_negative
from backend.domain.enums import AssetKind, AssetStatus, ProviderTier, RenderKind, RenderStatus

_EMPTY_JSON = text("'{}'::jsonb")


class Asset(Model):
    __tablename__ = "assets"
    __table_args__ = (
        enum_check("kind", AssetKind),
        enum_check("tier", ProviderTier),
        enum_check("status", AssetStatus),
        non_negative("cost_micro_usd"),
        Index(
            "uq_assets_provider_external_job_id",
            "provider",
            "external_job_id",
            unique=True,
            postgresql_where=text("external_job_id IS NOT NULL"),
        ),
    )

    channel_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("channels.id", ondelete="RESTRICT"), index=True
    )
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("workflow_runs.id", ondelete="SET NULL"), index=True
    )
    kind: Mapped[str] = mapped_column(String(16))
    provider: Mapped[str] = mapped_column(String(64))
    tier: Mapped[str] = mapped_column(String(8))
    model: Mapped[str | None] = mapped_column(String(128))
    external_job_id: Mapped[str | None] = mapped_column(String(256))
    uri: Mapped[str | None] = mapped_column(Text)
    sha256: Mapped[str | None] = mapped_column(String(64), index=True)
    mime_type: Mapped[str | None] = mapped_column(String(128))
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    width: Mapped[int | None] = mapped_column(Integer)
    height: Mapped[int | None] = mapped_column(Integer)
    license: Mapped[str | None] = mapped_column(Text)
    disclosure: Mapped[dict[str, Any]] = mapped_column(
        JSONB, default=dict, server_default=_EMPTY_JSON
    )
    cost_micro_usd: Mapped[int] = mapped_column(BigInteger, default=0)
    status: Mapped[str] = mapped_column(String(16), default=AssetStatus.PENDING.value)
    provenance: Mapped[dict[str, Any]] = mapped_column(
        JSONB, default=dict, server_default=_EMPTY_JSON
    )
    idempotency_key: Mapped[str | None] = mapped_column(String(128), unique=True)


class Render(Model):
    __tablename__ = "renders"
    __table_args__ = (enum_check("kind", RenderKind), enum_check("status", RenderStatus))

    run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workflow_runs.id", ondelete="CASCADE"), index=True
    )
    storyboard_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("storyboards.id", ondelete="RESTRICT"), index=True
    )
    kind: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16), default=RenderStatus.PENDING.value)
    # `render:<run>:<input_sha256>:<kind>`: one render per kind for each exact set of inputs.
    idempotency_key: Mapped[str | None] = mapped_column(String(128), unique=True)
    # SHA-256 of the canonical render inputs (timeline, asset hashes, editor version).
    input_sha256: Mapped[str | None] = mapped_column(String(64))
    uri: Mapped[str | None] = mapped_column(Text)
    sha256: Mapped[str | None] = mapped_column(String(64))
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    manifest_uri: Mapped[str | None] = mapped_column(Text)
    captions_uri: Mapped[str | None] = mapped_column(Text)  # SRT
    captions_vtt_uri: Mapped[str | None] = mapped_column(Text)
    contact_sheet_uri: Mapped[str | None] = mapped_column(Text)
    width: Mapped[int | None] = mapped_column(Integer)
    height: Mapped[int | None] = mapped_column(Integer)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    probe: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default=_EMPTY_JSON)
    qa_report: Mapped[dict[str, Any]] = mapped_column(
        JSONB, default=dict, server_default=_EMPTY_JSON
    )
