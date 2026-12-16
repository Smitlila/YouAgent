"""Orchestrator: validate a brief, create its runs, and start them durably (spec §04).

One transaction writes the brief, `count` queued runs, their `run.created` events, an
outbox event per run and an audit entry. The caller commits (`commit_and_kick`), so a run
can never exist without the event that starts it, and an event never refers to a run that
was rolled back. The workflow itself is the bounded graph in `backend.workflows.graph`.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.agents.base import prohibited_matches
from backend.agents.brief_parser import BriefDefaults
from backend.core.correlation import get_correlation_id
from backend.core.errors import ConflictError, ForbiddenError, NotFoundError, ValidationFailedError
from backend.db.models import AuditEvent, Brief, Channel, ChannelProfile, WorkflowRun
from backend.domain.brief import ProductionBrief
from backend.domain.enums import ActorType, RunStatus
from backend.workers.outbox import add_outbox_event
from backend.workflows.events import RunEventType, append_run_event

DEMO_CHANNEL_NAME = "Demo channel"


@dataclass(frozen=True, slots=True)
class CreatedBrief:
    brief: Brief
    runs: tuple[WorkflowRun, ...]
    created: bool  # False when an idempotent retry returned the existing brief


def brief_defaults(profile: ChannelProfile | None) -> BriefDefaults:
    if profile is None:
        return BriefDefaults(
            niche=None, language="en", target_seconds=45, style=None, timezone="UTC"
        )
    style = profile.visual_identity.get("style")
    return BriefDefaults(
        niche=profile.niche,
        language=profile.language,
        target_seconds=profile.target_seconds,
        style=str(style) if style else None,
        timezone=profile.timezone,
    )


def _owned_channel(session: Session, owner_id: uuid.UUID, channel_id: uuid.UUID) -> Channel:
    channel = session.get(Channel, channel_id)
    if channel is None:
        raise NotFoundError("Channel not found.", details={"channel_id": str(channel_id)})
    if channel.owner_id != owner_id:
        raise ForbiddenError("This channel belongs to another account.")
    return channel


def _same_request(existing: Brief, brief: ProductionBrief) -> bool:
    return (
        existing.channel_id == brief.channel_id
        and existing.prompt == brief.prompt
        and existing.count == brief.count
        and existing.target_seconds == brief.target_seconds
        and existing.budget_limit_micro_usd == brief.budget_limit_micro_usd
    )


def create_brief(
    session: Session,
    *,
    owner_id: uuid.UUID,
    brief: ProductionBrief,
    idempotency_key: str | None = None,
) -> CreatedBrief:
    """Stage the brief and its runs in the caller's transaction (no commit here)."""
    if idempotency_key is not None:
        existing = session.scalar(select(Brief).where(Brief.idempotency_key == idempotency_key))
        if existing is not None:
            if existing.created_by_id != owner_id or not _same_request(existing, brief):
                raise ConflictError("This idempotency key was already used for another brief.")
            earlier = tuple(
                session.scalars(
                    select(WorkflowRun)
                    .where(WorkflowRun.brief_id == existing.id)
                    .order_by(WorkflowRun.sequence)
                )
            )
            return CreatedBrief(brief=existing, runs=earlier, created=False)

    channel = _owned_channel(session, owner_id, brief.channel_id)
    profile = session.scalar(select(ChannelProfile).where(ChannelProfile.channel_id == channel.id))
    if profile is not None:
        hits = prohibited_matches(
            f"{brief.prompt} {brief.niche or ''}", list(profile.prohibited_topics)
        )
        if hits:
            raise ValidationFailedError(
                "The request mentions a topic this channel prohibits.",
                details={"prohibited": hits},
            )

    row = Brief(
        channel_id=channel.id,
        created_by_id=owner_id,
        prompt=brief.prompt,
        niche=brief.niche,
        language=brief.language,
        target_seconds=brief.target_seconds,
        count=brief.count,
        style=brief.style,
        budget_limit_micro_usd=brief.budget_limit_micro_usd,
        deadline=brief.deadline,
        approval_policy=brief.approval_policy.model_dump(mode="json"),
        schema_version=brief.schema_version,
        idempotency_key=idempotency_key,
    )
    session.add(row)
    session.flush()
    runs: list[WorkflowRun] = []
    for sequence in range(1, brief.count + 1):
        run = WorkflowRun(
            brief_id=row.id,
            channel_id=channel.id,
            sequence=sequence,
            status=RunStatus.QUEUED.value,
            idempotency_key=f"{idempotency_key}:{sequence}" if idempotency_key else None,
        )
        session.add(run)
        session.flush()
        append_run_event(
            session, run.id, RunEventType.CREATED, {"brief_id": str(row.id), "sequence": sequence}
        )
        add_outbox_event(session, "workflow.advance", {"run_id": str(run.id)})
        runs.append(run)
    session.add(
        AuditEvent(
            actor_type=ActorType.USER.value,
            actor_user_id=owner_id,
            action="brief.created",
            target_type="brief",
            target_id=row.id,
            summary=f"{brief.count} run(s), target {brief.target_seconds}s",
            correlation_id=get_correlation_id(),
        )
    )
    return CreatedBrief(brief=row, runs=tuple(runs), created=True)


def ensure_demo_channel(session: Session, owner_id: uuid.UUID, *, now: datetime) -> Channel:
    """The owner's first channel, or a demo channel with no niche assumed (spec §01)."""
    channel = session.scalar(
        select(Channel).where(Channel.owner_id == owner_id).order_by(Channel.created_at)
    )
    if channel is not None:
        return channel
    channel = Channel(owner_id=owner_id, name=DEMO_CHANNEL_NAME)
    session.add(channel)
    session.flush()
    session.add(ChannelProfile(channel_id=channel.id))
    session.add(
        AuditEvent(
            actor_type=ActorType.USER.value,
            actor_user_id=owner_id,
            action="channel.created",
            target_type="channel",
            target_id=channel.id,
            summary=f"demo channel created {now.date().isoformat()}",
            correlation_id=get_correlation_id(),
        )
    )
    session.flush()
    return channel
