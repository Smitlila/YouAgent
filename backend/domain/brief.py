"""ProductionBrief (spec §05) and the approval policy it carries. Versioned schemas."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

BRIEF_SCHEMA_VERSION: Literal[1] = 1


class ApprovalPolicy(BaseModel):
    """What needs the owner. Defaults are the safest settings (spec §01, §09)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal[1] = 1
    # A run whose generation estimate exceeds this pauses in `awaiting_spend_approval`.
    # $0 by default: no autonomous spending (spec §01). Mock runs estimate $0.
    spend_auto_approve_micro_usd: int = Field(default=0, ge=0, le=1_000_000_000)
    # Human review before publishing stays required by default (spec §09).
    require_publish_approval: bool = True


class ProductionBrief(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    schema_version: Literal[1] = BRIEF_SCHEMA_VERSION
    channel_id: uuid.UUID
    prompt: str = Field(min_length=3, max_length=2000)
    niche: str | None = Field(default=None, max_length=200)
    language: str = Field(default="en", pattern=r"^[a-z]{2}(-[A-Z]{2})?$")
    target_seconds: int = Field(default=45, ge=15, le=180)
    count: int = Field(default=1, ge=1, le=10)
    style: str | None = Field(default=None, max_length=200)
    budget_limit_micro_usd: int | None = Field(default=None, ge=0, le=1_000_000_000)
    deadline: AwareDatetime | None = None
    approval_policy: ApprovalPolicy = ApprovalPolicy()


class ParsedBrief(BaseModel):
    """Output of the brief parser: the brief fields plus what was assumed, for the preview."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    prompt: str
    niche: str | None
    language: str
    target_seconds: int
    count: int
    style: str | None
    budget_limit_micro_usd: int | None
    deadline: datetime | None
    defaults_used: tuple[str, ...]

    def to_brief(
        self, channel_id: uuid.UUID, approval_policy: ApprovalPolicy | None = None
    ) -> ProductionBrief:
        return ProductionBrief(
            channel_id=channel_id,
            prompt=self.prompt,
            niche=self.niche,
            language=self.language,
            target_seconds=self.target_seconds,
            count=self.count,
            style=self.style,
            budget_limit_micro_usd=self.budget_limit_micro_usd,
            deadline=self.deadline,
            approval_policy=approval_policy or ApprovalPolicy(),
        )
