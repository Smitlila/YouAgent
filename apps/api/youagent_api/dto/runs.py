"""Briefs, runs, step attempts and run actions."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from backend.domain.brief import ApprovalPolicy
from youagent_api.schemas import StrictModel


class BriefCreate(StrictModel):
    channel_id: uuid.UUID
    prompt: str = Field(min_length=3, max_length=2000)
    niche: str | None = Field(default=None, max_length=200)
    language: str | None = Field(default=None, pattern=r"^[a-z]{2}(-[A-Z]{2})?$")
    target_seconds: int | None = Field(default=None, ge=15, le=180)
    count: int = Field(default=1, ge=1, le=10)
    style: str | None = Field(default=None, max_length=200)
    budget_limit_micro_usd: int | None = Field(default=None, ge=0, le=1_000_000_000)
    deadline: AwareDatetime | None = None
    approval_policy: ApprovalPolicy | None = Field(
        default=None, description="Defaults to the channel profile's policy."
    )


class BriefOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    channel_id: uuid.UUID
    prompt: str
    niche: str | None
    language: str
    target_seconds: int
    count: int
    style: str | None
    budget_limit_micro_usd: int | None
    deadline: datetime | None
    approval_policy: dict[str, Any]
    created_at: datetime


class RunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    brief_id: uuid.UUID
    channel_id: uuid.UUID
    sequence: int
    status: str
    current_step: str | None
    error_code: str | None
    error_message: str | None
    current_script_id: uuid.UUID | None
    current_storyboard_id: uuid.UUID | None
    current_render_id: uuid.UUID | None
    current_metadata_id: uuid.UUID | None
    spend_estimate_micro_usd: int | None
    spend_decision: str | None
    started_at: datetime | None
    finished_at: datetime | None
    canceled_at: datetime | None
    created_at: datetime
    updated_at: datetime


class BriefCreated(BaseModel):
    brief: BriefOut
    runs: list[RunOut]


class RunCreate(StrictModel):
    brief_id: uuid.UUID


class StepAttemptOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    step: str
    attempt: int
    status: str
    started_at: datetime
    finished_at: datetime | None
    error_kind: str | None
    error_message: str | None
    cost_micro_usd: int


class RunDetail(RunOut):
    brief: BriefOut
    attempts: list[StepAttemptOut]
    actions: list[str] = Field(description="What the owner can do with this run now.")


class InFlightCallOut(BaseModel):
    provider: str
    model: str | None
    reserved_micro_usd: int
    external_job_id: str | None
    status: str


class CancelOut(BaseModel):
    run: RunOut
    in_flight: list[InFlightCallOut] = Field(
        description="Paid calls already sent; they may still be charged (spec §09)."
    )


class SpendDecisionIn(StrictModel):
    approve: bool


class ParseIn(StrictModel):
    prompt: str = Field(min_length=3, max_length=2000)
    channel_id: uuid.UUID | None = Field(
        default=None, description="Defaults to your first channel (a demo channel is not made)."
    )


class ProviderUse(BaseModel):
    category: str
    provider: str
    tier: str
    model: str
    enabled: bool
    reason: str | None


class ParseOut(BaseModel):
    brief: BriefCreate | None = Field(description="Ready to POST to /briefs (null: no channel).")
    defaults_used: list[str]
    estimated_cost_micro_usd: int | None = Field(
        description="0 when every active provider is free; null when a paid provider is "
        "active (the exact quote is made after storyboarding, before any paid call)."
    )
    providers: list[ProviderUse]
    notes: list[str]
