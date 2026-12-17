"""Assets, renders, approvals and publish jobs."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from backend.domain.enums import PrivacyStatus
from youagent_api.schemas import StrictModel


class AssetOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    channel_id: uuid.UUID
    run_id: uuid.UUID | None
    kind: str
    provider: str
    tier: str
    model: str | None
    external_job_id: str | None
    sha256: str | None
    mime_type: str | None
    size_bytes: int | None
    duration_ms: int | None
    width: int | None
    height: int | None
    license: str | None
    disclosure: dict[str, Any]
    cost_micro_usd: int
    status: str
    created_at: datetime
    is_mock: bool = False
    download_url: str | None = Field(default=None, description="Short-lived presigned URL.")


class RenderFiles(BaseModel):
    video: str | None
    manifest: str | None
    captions_srt: str | None
    captions_vtt: str | None
    contact_sheet: str | None


class RenderOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    run_id: uuid.UUID
    storyboard_id: uuid.UUID
    kind: str
    status: str
    sha256: str | None
    size_bytes: int | None
    width: int | None
    height: int | None
    duration_ms: int | None
    probe: dict[str, Any]
    qa_report: dict[str, Any]
    created_at: datetime
    is_current: bool = False
    files: RenderFiles | None = Field(
        default=None, description="Short-lived presigned URLs (detail views only)."
    )


class ApproveIn(StrictModel):
    render_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    metadata_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    scheduled_at: AwareDatetime | None = None
    privacy_status: PrivacyStatus = PrivacyStatus.PRIVATE


class ApprovalOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    render_id: uuid.UUID
    channel_id: uuid.UUID
    render_sha256: str
    metadata_sha256: str
    publish_metadata_id: uuid.UUID
    privacy_status: str
    scheduled_at: datetime | None
    approver_id: uuid.UUID
    approved_at: datetime
    status: str


class PublishJobIn(StrictModel):
    approval_id: uuid.UUID
