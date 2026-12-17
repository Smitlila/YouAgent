"""Budget, audit, analytics, topics and provider status."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict


class ProviderSpendOut(BaseModel):
    provider: str
    spent_micro_usd: int


class BudgetOut(BaseModel):
    month: str
    day: str
    monthly_limit_micro_usd: int
    daily_limit_micro_usd: int
    spent_month_micro_usd: int
    spent_today_micro_usd: int
    held_micro_usd: int
    remaining_month_micro_usd: int
    remaining_today_micro_usd: int
    unknown_outcomes: int
    by_provider: list[ProviderSpendOut]
    live_mode: bool


class AuditOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    actor_type: str
    actor_user_id: uuid.UUID | None
    action: str
    target_type: str | None
    target_id: uuid.UUID | None
    summary: str | None
    correlation_id: str | None
    created_at: datetime


class AnalyticsOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    publish_job_id: uuid.UUID
    metric_window: str
    metrics: dict[str, Any]
    source: str
    fetched_at: datetime


class TopicOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    channel_id: uuid.UUID
    run_id: uuid.UUID | None
    title: str
    relevance: float | None
    freshness: float | None
    evidence: float | None
    originality: float | None
    est_cost_micro_usd: int | None
    rationale: str | None
    status: str
    origin: str
    created_at: datetime


class ProviderOut(BaseModel):
    category: str
    provider: str
    tier: str
    model: str
    enabled: bool
    reason: str | None
