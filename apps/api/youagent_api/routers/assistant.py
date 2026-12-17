"""`POST /assistant/parse`: a prompt becomes a brief preview. No side effects (D-018)."""

from __future__ import annotations

from fastapi import APIRouter
from sqlalchemy import select

from backend.agents.brief_parser import parse_brief
from backend.agents.orchestrator import brief_defaults
from backend.core.clock import utcnow
from backend.db.models import Channel, ChannelProfile
from backend.domain.brief import ApprovalPolicy
from backend.domain.enums import ProviderTier
from backend.providers.base import ProviderCategory
from youagent_api.access import check_channel
from youagent_api.constants import API_PREFIX
from youagent_api.deps import DbDep, OwnerDep, WorkflowDep
from youagent_api.dto.runs import BriefCreate, ParseIn, ParseOut, ProviderUse
from youagent_api.routers._common import errors

router = APIRouter(prefix=API_PREFIX, tags=["assistant"])


def provider_uses(workflow: WorkflowDep) -> list[ProviderUse]:
    uses = []
    for category in ProviderCategory:
        info = workflow.registry.status(category)
        uses.append(
            ProviderUse(
                category=category.value,
                provider=info.name,
                tier=info.tier.value,
                model=info.model,
                enabled=info.enabled,
                reason=info.reason,
            )
        )
    return uses


@router.post(
    "/assistant/parse",
    response_model=ParseOut,
    responses=errors(404, 422),
    summary="Preview the brief a prompt would create (creates nothing)",
)
def parse(body: ParseIn, auth: OwnerDep, db: DbDep, workflow: WorkflowDep) -> ParseOut:
    if body.channel_id is not None:
        channel: Channel | None = check_channel(db, body.channel_id, auth.user.id)
    else:
        channel = db.scalar(
            select(Channel).where(Channel.owner_id == auth.user.id).order_by(Channel.id)
        )
    profile = (
        db.scalar(select(ChannelProfile).where(ChannelProfile.channel_id == channel.id))
        if channel is not None
        else None
    )
    parsed = parse_brief(body.prompt, defaults=brief_defaults(profile), now=utcnow())
    providers = provider_uses(workflow)
    paid = [p for p in providers if p.tier == ProviderTier.PAID.value]
    notes = [
        "Nothing has been created. POST the brief to /briefs to start.",
        "The research step may be judged unsuitable for this topic; it will say so.",
    ]
    if channel is None:
        notes.insert(0, "You have no channel yet: create one (POST /channels) first.")
    if any(p.tier == ProviderTier.MOCK.value for p in providers):
        notes.append("Mock providers are active: the output is a labelled test render.")
    brief = None
    if channel is not None:
        policy = ApprovalPolicy.model_validate(profile.approval_policy) if profile else None
        brief = BriefCreate(
            channel_id=channel.id,
            prompt=parsed.prompt,
            niche=parsed.niche,
            language=parsed.language,
            target_seconds=parsed.target_seconds,
            count=parsed.count,
            style=parsed.style,
            budget_limit_micro_usd=parsed.budget_limit_micro_usd,
            deadline=parsed.deadline,
            approval_policy=policy,
        )
    return ParseOut(
        brief=brief,
        defaults_used=list(parsed.defaults_used),
        estimated_cost_micro_usd=None if paid else 0,
        providers=providers,
        notes=notes,
    )
