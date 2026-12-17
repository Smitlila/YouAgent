"""Budget, audit log, analytics, topics and provider status (read-only)."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Query
from sqlalchemy import or_, select

from backend.budget.summary import budget_summary
from backend.core.clock import utcnow
from backend.db.models import AnalyticsSnapshot, AuditEvent, PublishJob, Topic
from backend.domain.enums import TopicStatus
from youagent_api.access import my_channel_ids
from youagent_api.constants import API_PREFIX
from youagent_api.deps import DbDep, OwnerDep, SettingsDep, WorkflowDep
from youagent_api.dto.ops import (
    AnalyticsOut,
    AuditOut,
    BudgetOut,
    ProviderOut,
    ProviderSpendOut,
    TopicOut,
)
from youagent_api.pagination import CursorQuery, LimitQuery, Page, paginate
from youagent_api.routers._common import errors
from youagent_api.routers.assistant import provider_uses

router = APIRouter(prefix=API_PREFIX, tags=["operations"])


@router.get(
    "/budget",
    response_model=BudgetOut,
    responses=errors(),
    summary="Spend, holds and limits for this month and today",
)
def get_budget(auth: OwnerDep, db: DbDep, settings: SettingsDep) -> BudgetOut:
    summary = budget_summary(db, auth.user.id, now=utcnow())
    return BudgetOut(
        month=summary.month,
        day=summary.day,
        monthly_limit_micro_usd=summary.monthly_limit_micro_usd,
        daily_limit_micro_usd=summary.daily_limit_micro_usd,
        spent_month_micro_usd=summary.spent_month_micro_usd,
        spent_today_micro_usd=summary.spent_today_micro_usd,
        held_micro_usd=summary.held_micro_usd,
        remaining_month_micro_usd=summary.remaining_month_micro_usd,
        remaining_today_micro_usd=summary.remaining_today_micro_usd,
        unknown_outcomes=summary.unknown_outcomes,
        by_provider=[
            ProviderSpendOut(provider=p.provider, spent_micro_usd=p.spent_micro_usd)
            for p in summary.by_provider
        ],
        live_mode=settings.live_mode,
    )


@router.get(
    "/audit",
    response_model=Page[AuditOut],
    responses=errors(422),
    summary="Audit log, newest first",
)
def list_audit(
    *,
    auth: OwnerDep,
    db: DbDep,
    limit: LimitQuery = 20,
    cursor: CursorQuery = None,
    action: str | None = Query(default=None, max_length=64, description="Exact action name."),
    target_id: uuid.UUID | None = None,
) -> Page[AuditOut]:
    # Your own actions plus system ones (single-owner deployment: D-002).
    query = select(AuditEvent).where(
        or_(AuditEvent.actor_user_id == auth.user.id, AuditEvent.actor_user_id.is_(None))
    )
    if action is not None:
        query = query.where(AuditEvent.action == action)
    if target_id is not None:
        query = query.where(AuditEvent.target_id == target_id)
    return paginate(
        db, query, AuditEvent.id, limit=limit, cursor=cursor, convert=AuditOut.model_validate
    )


@router.get(
    "/analytics",
    response_model=Page[AnalyticsOut],
    responses=errors(422),
    summary="Analytics snapshots of published videos (empty until M7)",
)
def list_analytics(
    auth: OwnerDep,
    db: DbDep,
    limit: LimitQuery = 20,
    cursor: CursorQuery = None,
    publish_job_id: uuid.UUID | None = None,
) -> Page[AnalyticsOut]:
    query = (
        select(AnalyticsSnapshot)
        .join(PublishJob, PublishJob.id == AnalyticsSnapshot.publish_job_id)
        .where(PublishJob.channel_id.in_(my_channel_ids(auth.user.id)))
    )
    if publish_job_id is not None:
        query = query.where(AnalyticsSnapshot.publish_job_id == publish_job_id)
    return paginate(
        db,
        query,
        AnalyticsSnapshot.id,
        limit=limit,
        cursor=cursor,
        convert=AnalyticsOut.model_validate,
    )


@router.get(
    "/topics",
    response_model=Page[TopicOut],
    responses=errors(422),
    summary="Researched topics, newest first",
)
def list_topics(
    *,
    auth: OwnerDep,
    db: DbDep,
    limit: LimitQuery = 20,
    cursor: CursorQuery = None,
    channel_id: uuid.UUID | None = None,
    topic_status: TopicStatus | None = Query(default=None, alias="status"),
) -> Page[TopicOut]:
    query = select(Topic).where(Topic.channel_id.in_(my_channel_ids(auth.user.id)))
    if channel_id is not None:
        query = query.where(Topic.channel_id == channel_id)
    if topic_status is not None:
        query = query.where(Topic.status == topic_status.value)
    return paginate(
        db, query, Topic.id, limit=limit, cursor=cursor, convert=TopicOut.model_validate
    )


@router.get(
    "/providers",
    response_model=list[ProviderOut],
    responses=errors(),
    summary="Active provider per category, its tier and whether it is usable",
)
def list_providers(auth: OwnerDep, workflow: WorkflowDep) -> list[ProviderOut]:
    return [ProviderOut.model_validate(use.model_dump()) for use in provider_uses(workflow)]
