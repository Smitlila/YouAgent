"""Channels and channel profiles."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any
from zoneinfo import available_timezones

from pydantic import BaseModel, ConfigDict, Field, field_validator

from backend.domain.brief import ApprovalPolicy
from youagent_api.schemas import StrictModel

MAX_BUDGET_MICRO_USD = 10_000_000_000  # $10,000: a sanity bound, not a recommendation
Topic = Annotated[str, Field(min_length=1, max_length=100)]
ShortText = Annotated[str, Field(min_length=1, max_length=200)]


class ChannelOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    youtube_channel_id: str | None
    connection_status: str
    public_publishing_enabled: bool
    planner_enabled: bool
    created_at: datetime
    updated_at: datetime


class ChannelCreate(StrictModel):
    name: str = Field(min_length=1, max_length=120)


class ChannelPatch(StrictModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    public_publishing_enabled: bool | None = Field(
        default=None,
        description="Allow `unlisted`/`public` approvals. Off by default: uploads are private.",
    )


def _small_map(value: dict[str, Any]) -> dict[str, Any]:
    if len(value) > 20:
        raise ValueError("at most 20 keys")
    for key, item in value.items():
        if len(key) > 50 or not isinstance(item, str | int | float | bool) or len(str(item)) > 200:
            raise ValueError("keys up to 50 characters; values plain and up to 200 characters")
    return value


class ProfileFields(StrictModel):
    niche: str | None = Field(default=None, max_length=200)
    audience: str | None = Field(default=None, max_length=1000)
    language: str | None = Field(default=None, pattern=r"^[a-z]{2}(-[A-Z]{2})?$")
    tone: str | None = Field(default=None, max_length=200)
    visual_identity: dict[str, Any] | None = None
    voice: dict[str, Any] | None = None
    target_seconds: int | None = Field(default=None, ge=15, le=180)
    frequency_per_day: int | None = Field(default=None, ge=0, le=10)
    timezone: str | None = Field(default=None, max_length=64)
    prohibited_topics: list[Topic] | None = Field(default=None, max_length=50)
    approval_policy: ApprovalPolicy | None = None
    monthly_budget_micro_usd: int | None = Field(default=None, ge=0, le=MAX_BUDGET_MICRO_USD)
    per_run_budget_micro_usd: int | None = Field(default=None, ge=0, le=MAX_BUDGET_MICRO_USD)

    @field_validator("visual_identity", "voice")
    @classmethod
    def _maps(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        return None if value is None else _small_map(value)

    @field_validator("timezone")
    @classmethod
    def _tz(cls, value: str | None) -> str | None:
        if value is not None and value not in available_timezones():
            raise ValueError("unknown IANA time zone")
        return value


class ProfileCreate(ProfileFields):
    channel_id: uuid.UUID


class ProfilePatch(ProfileFields):
    pass


class ProfileOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    channel_id: uuid.UUID
    revision: int
    niche: str | None
    audience: str | None
    language: str
    tone: str | None
    visual_identity: dict[str, Any]
    voice: dict[str, Any]
    target_seconds: int
    frequency_per_day: int
    timezone: str
    prohibited_topics: list[str]
    approval_policy: dict[str, Any]
    monthly_budget_micro_usd: int
    per_run_budget_micro_usd: int
    updated_at: datetime
