"""Workflow nodes (D-007). The graph state holds only `run_id` and a `halted` flag.

Each node:
- loads facts from PostgreSQL (the source of truth) and stops (`halted`) if the run is no
  longer in a state this node may continue from (canceled, failed, ...);
- is idempotent: it checks for its persisted output first, so a re-delivered task or a lost
  checkpoint never redoes finished work or creates duplicate assets;
- records a `step_attempts` row and progress events;
- turns domain failures into `failed` / `blocked` with a reason code. Infrastructure errors
  (database, object storage) propagate so the task is retried; the abandoned attempt is
  closed as `interrupted` on the next execution, and a step abandoned too often fails the
  run instead of looping.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, TypedDict

from langgraph.errors import GraphBubbleUp
from langgraph.types import interrupt
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from backend.agents import media
from backend.agents.base import AgentTools
from backend.agents.research import InsufficientEvidenceError, research_topic
from backend.agents.script import ClaimRef, ScriptInput, full_narration, write_script
from backend.agents.storyboard import StoryboardInput, plan_storyboard
from backend.agents.strategy import StrategyInput, choose_topic
from backend.agents.structured import LLMOutputInvalidError
from backend.core.errors import (
    BudgetExceededError,
    PricingUnknownError,
    ProviderDisabledError,
    ServiceUnavailableError,
    ValidationFailedError,
)
from backend.core.logging import get_logger
from backend.db.models import (
    Asset,
    Claim,
    ClaimSource,
    Render,
    Scene,
    Script,
    Source,
    Storyboard,
    Topic,
    WorkflowRun,
)
from backend.domain.enums import (
    AssetKind,
    AssetStatus,
    ClaimStatus,
    QAVerdict,
    RunStatus,
    RunStopReason,
    SpendDecision,
    StepStatus,
    TopicOrigin,
    TopicStatus,
    WorkflowStep,
)
from backend.editing.proc import MediaToolError
from backend.providers.base import (
    AlignmentRequest,
    MediaResult,
    ProviderCategory,
    ProviderError,
    ProviderErrorKind,
    WordTiming,
)
from backend.workflows import calls, production
from backend.workflows.context import RunFacts, WorkflowContext, load_facts
from backend.workflows.events import RunEventType, append_run_event
from backend.workflows.runs import (
    ensure_status,
    failed_attempt_count,
    finish_attempt,
    get_run,
    lock_run_first,
    start_attempt,
    transition_run,
)
from backend.workflows.state_machine import PROCESSING

log = get_logger(__name__)

_INFRASTRUCTURE_ERRORS: tuple[type[BaseException], ...] = (
    SQLAlchemyError,
    ServiceUnavailableError,
)
ALIGNMENT_SCHEMA_VERSION = production.ALIGNMENT_SCHEMA_VERSION


class GraphState(TypedDict, total=False):
    run_id: str
    halted: bool


HALT: GraphState = {"halted": True}
CONTINUE: GraphState = {}


@dataclass(frozen=True, slots=True)
class Failure:
    status: RunStatus
    reason: RunStopReason
    message: str


def classify(exc: Exception) -> Failure:  # noqa: PLR0911 - a flat error-to-outcome table
    """Map a step failure to the run's next state and a stable reason code."""
    message = str(exc)[:1000]
    match exc:
        case BudgetExceededError():
            return Failure(RunStatus.BLOCKED, RunStopReason.BUDGET_EXCEEDED, message)
        case PricingUnknownError():
            return Failure(RunStatus.BLOCKED, RunStopReason.PRICING_UNKNOWN, message)
        case ProviderDisabledError():
            return Failure(RunStatus.BLOCKED, RunStopReason.PROVIDER_DISABLED, message)
        case ProviderError(kind=ProviderErrorKind.UNKNOWN_OUTCOME):
            return Failure(RunStatus.BLOCKED, RunStopReason.AMBIGUOUS_PAID_OUTCOME, message)
        case ProviderError():
            return Failure(
                RunStatus.FAILED, RunStopReason.PROVIDER_ERROR, f"{exc.kind.value}: {message}"
            )
        case LLMOutputInvalidError():
            return Failure(RunStatus.FAILED, RunStopReason.LLM_OUTPUT_INVALID, message)
        case InsufficientEvidenceError():
            return Failure(RunStatus.FAILED, RunStopReason.INSUFFICIENT_EVIDENCE, message)
        case ValidationFailedError():
            return Failure(RunStatus.FAILED, RunStopReason.VALIDATION_ERROR, message)
        case MediaToolError():
            return Failure(RunStatus.FAILED, RunStopReason.RENDER_ERROR, message)
        case _:
            return Failure(
                RunStatus.FAILED, RunStopReason.INTERNAL_ERROR, f"{type(exc).__name__}: {message}"
            )


StepBody = Callable[[WorkflowContext, RunFacts, uuid.UUID], None]
DoneCheck = Callable[[Session, WorkflowRun], bool]


def _stop_run(ctx: WorkflowContext, run_id: uuid.UUID, failure: Failure) -> None:
    with ctx.sessions() as session, session.begin():
        # Locked like cancel_run, so a cancel cannot slip in between this check and the move.
        current = RunStatus(get_run(session, run_id, for_update=True).status)
        if current in {RunStatus.FAILED, RunStatus.BLOCKED, RunStatus.CANCELED}:
            return
        transition_run(
            session,
            run_id,
            failure.status,
            error_code=failure.reason.value,
            error_message=failure.message,
        )


def run_step(
    ctx: WorkflowContext,
    state: GraphState,
    *,
    step: WorkflowStep,
    status: RunStatus,
    enter_from: frozenset[RunStatus],
    body: StepBody,
    done: DoneCheck | None = None,
) -> GraphState:
    run_id = uuid.UUID(state["run_id"])
    with ctx.sessions() as session, session.begin():
        # Row lock, like cancel_run: the status checked here is still the status when the
        # step moves the run and opens its attempt, so a concurrent cancel either lands first
        # (and the step halts) or waits until the attempt exists (and is closed normally).
        run = get_run(session, run_id, for_update=True)
        # A finished step is skipped whatever the run's status: a retried run restarts the
        # graph from the top and must pass through its completed steps to the failed one.
        if done is not None and done(session, run):
            return CONTINUE
        current = RunStatus(run.status)
        if current not in enter_from | {status}:
            log.info("step_not_applicable", step=step.value, status=run.status)
            if current in PROCESSING:
                # The run says it is processing, but this unfinished step cannot run from
                # its stage: stopping it beats a recovery sweep that re-queues it forever.
                transition_run(
                    session, run_id, RunStatus.FAILED,
                    error_code=RunStopReason.INTERNAL_ERROR.value,
                    error_message=f"The {step.value} step cannot run while the run is "
                    f"{current.value}.",
                )  # fmt: skip
            return HALT
        abandoned = failed_attempt_count(session, run_id, step, since=run.last_retry_at)
        if abandoned >= ctx.settings.workflow_max_step_attempts:
            transition_run(
                session, run_id, RunStatus.FAILED,
                error_code=RunStopReason.TOO_MANY_ATTEMPTS.value,
                error_message=f"The {step.value} step failed {abandoned} times.",
            )  # fmt: skip
            return HALT
        ensure_status(session, run_id, status)
        attempt_id = start_attempt(session, run_id, step).id
        facts = load_facts(session, run_id)
    try:
        body(ctx, facts, attempt_id)
    except GraphBubbleUp:
        raise  # LangGraph control flow (interrupts), never a failure
    except _INFRASTRUCTURE_ERRORS:
        raise  # retried by the task; the attempt is closed as `interrupted` next time
    except Exception as exc:
        failure = classify(exc)
        if failure.reason == RunStopReason.INTERNAL_ERROR:
            log.exception("step_internal_error", step=step.value)
        else:
            log.warning("step_failed", step=step.value, reason=failure.reason.value)
        with ctx.sessions() as session, session.begin():
            finish_attempt(
                session,
                attempt_id,
                StepStatus.FAILED,
                error_kind=failure.reason.value,
                error_message=failure.message,
            )
        _stop_run(ctx, run_id, failure)
        return HALT
    with ctx.sessions() as session, session.begin():
        finish_attempt(session, attempt_id, StepStatus.SUCCEEDED)
    return CONTINUE


def _tools(ctx: WorkflowContext, facts: RunFacts, attempt_id: uuid.UUID) -> AgentTools:
    return AgentTools(
        llm=calls.make_llm_call(ctx, facts, attempt_id),
        search=calls.make_search_call(ctx, facts, attempt_id),
    )


# ------------------------------------------------------------------------- research
def _research_done(session: Session, run: WorkflowRun) -> bool:
    return session.scalar(select(Topic.id).where(Topic.run_id == run.id).limit(1)) is not None


def _research(ctx: WorkflowContext, facts: RunFacts, attempt_id: uuid.UUID) -> None:
    tools = _tools(ctx, facts, attempt_id)
    with ctx.sessions() as session:
        existing = tuple(
            session.scalars(
                select(Topic.title).where(
                    Topic.channel_id == facts.channel_id,
                    Topic.run_id.is_not(None),
                    Topic.run_id != facts.run_id,
                )
            )
        )
    topic = choose_topic(
        tools,
        StrategyInput(
            prompt=facts.prompt, niche=facts.niche, style=facts.style, language=facts.language,
            existing_titles=existing, pick_index=facts.sequence - 1, seed=facts.seed,
            prohibited_topics=facts.prohibited_topics,
        ),
    )  # fmt: skip
    research = research_topic(tools, topic=topic.title, language=facts.language, seed=facts.seed)
    search_provider = ctx.registry.entry(ProviderCategory.SEARCH)[0]
    with ctx.sessions() as session, session.begin():
        session.add(
            Topic(
                channel_id=facts.channel_id, run_id=facts.run_id, title=topic.title,
                normalized_title=topic.normalized_title, relevance=topic.relevance,
                freshness=topic.freshness, evidence=topic.evidence,
                originality=topic.originality, rationale=topic.rationale,
                status=TopicStatus.USED.value, origin=TopicOrigin.STRATEGY.value,
            )
        )  # fmt: skip
        sources: dict[str, Source] = {}
        for draft in research.sources:
            source = Source(
                run_id=facts.run_id, url=draft.url, title=draft.title,
                publisher=draft.publisher, retrieved_at=draft.retrieved_at,
                content_sha256=draft.content_sha256, license_note=draft.license_note,
                provider=search_provider,
            )  # fmt: skip
            session.add(source)
            sources[draft.ref] = source
        session.flush()
        for claim_draft in research.claims:
            claim = Claim(
                run_id=facts.run_id,
                text=claim_draft.text,
                confidence=claim_draft.confidence,
                status=(ClaimStatus.SUPPORTED if claim_draft.supported
                        else ClaimStatus.UNSUPPORTED).value,
                uncertainty_note=None if claim_draft.supported
                else "The quoted evidence was not found in the cited source.",
            )  # fmt: skip
            session.add(claim)
            session.flush()
            session.add(
                ClaimSource(
                    claim_id=claim.id,
                    source_id=sources[claim_draft.source_ref].id,
                    evidence_quote=claim_draft.evidence_quote,
                )
            )


# --------------------------------------------------------------------------- script
def _supported_claims(session: Session, run_id: uuid.UUID) -> list[Claim]:
    return list(
        session.scalars(
            select(Claim)
            .where(Claim.run_id == run_id, Claim.status == ClaimStatus.SUPPORTED.value)
            .order_by(Claim.created_at, Claim.id)
        )
    )


def _claim_refs(claims: list[Claim]) -> tuple[dict[str, uuid.UUID], tuple[ClaimRef, ...]]:
    refs = {f"c{i + 1}": claim.id for i, claim in enumerate(claims)}
    return refs, tuple(ClaimRef(ref=f"c{i + 1}", text=c.text) for i, c in enumerate(claims))


def _script(ctx: WorkflowContext, facts: RunFacts, attempt_id: uuid.UUID) -> None:
    with ctx.sessions() as session:
        topic = session.scalars(select(Topic).where(Topic.run_id == facts.run_id)).one()
        refs, claim_refs = _claim_refs(_supported_claims(session, facts.run_id))
    draft = write_script(
        _tools(ctx, facts, attempt_id),
        ScriptInput(topic=topic.title, claims=claim_refs, target_seconds=facts.target_seconds,
                    style=facts.style, language=facts.language, seed=facts.seed),
    )  # fmt: skip
    with ctx.sessions() as session, session.begin():
        run = lock_run_first(session, facts.run_id)
        script = Script(
            run_id=facts.run_id, revision=1, hook=draft.hook, body=draft.body,
            payoff=draft.payoff, claim_ids=[refs[r] for r in draft.claim_refs],
            est_seconds=draft.est_seconds, word_count=draft.word_count,
            language=facts.language,
        )  # fmt: skip
        session.add(script)
        session.flush()
        run.current_script_id = script.id


# ----------------------------------------------------------------------- storyboard
def scene_estimate(ctx: WorkflowContext, asset_type: str) -> int:
    """Quoted cost (with retry margin) of one scene's visuals: a still, plus a clip if any.

    A clip is quoted at the maximum clip length: re-timing from the real narration can
    lengthen a scene, so the estimate is an upper bound rather than a guess.
    """
    image_entry = ctx.registry.entry(ProviderCategory.IMAGE)[1]
    still = media.still_request(
        visual_prompt="estimate", style="estimate", run_seed=0, scene_index=0, caption=""
    )
    total = ctx.guard.quote(
        image_entry.pricing, ctx.registry.image().estimate_usage(still).quantities
    )
    if media.needs_clip(asset_type):
        video_entry = ctx.registry.entry(ProviderCategory.VIDEO)[1]
        clip = media.clip_request(
            visual_prompt="estimate", first_frame_path=media.PLACEHOLDER_FRAME,
            duration_ms=media.MAX_CLIP_SECONDS * 1000, run_seed=0,
            scene_index=0, motion="static",
        )  # fmt: skip
        total += ctx.guard.quote(
            video_entry.pricing, ctx.registry.video().estimate_usage(clip).quantities
        )
    return total


def _storyboard(ctx: WorkflowContext, facts: RunFacts, attempt_id: uuid.UUID) -> None:
    with ctx.sessions() as session:
        run = get_run(session, facts.run_id)
        script = session.get_one(Script, run.current_script_id)
        refs, claim_refs = _claim_refs(_supported_claims(session, facts.run_id))
        script_id = script.id
        narration = full_narration(script.hook, script.body, script.payoff)
    draft = plan_storyboard(
        _tools(ctx, facts, attempt_id),
        StoryboardInput(narration=narration, claims=claim_refs,
                        target_seconds=facts.target_seconds, style=facts.style,
                        seed=facts.seed),
    )  # fmt: skip
    with ctx.sessions() as session, session.begin():
        run = lock_run_first(session, facts.run_id)
        last = session.scalar(
            select(func.max(Storyboard.revision)).where(Storyboard.run_id == facts.run_id)
        )
        storyboard = Storyboard(
            run_id=facts.run_id, revision=(last or 0) + 1, script_id=script_id,
            total_duration_ms=draft.total_duration_ms,
            style={"visual_style": draft.visual_style},
        )  # fmt: skip
        session.add(storyboard)
        session.flush()
        for scene in draft.scenes:
            session.add(
                Scene(
                    storyboard_id=storyboard.id, scene_index=scene.index,
                    start_ms=scene.start_ms, duration_ms=scene.duration_ms,
                    narration=scene.narration, visual_prompt=scene.visual_prompt,
                    asset_type=scene.asset_type.value,
                    claim_ids=[refs[r] for r in scene.claim_refs],
                    motion=scene.motion.value, transition=scene.transition.value,
                    est_cost_micro_usd=scene_estimate(ctx, scene.asset_type.value),
                )
            )  # fmt: skip
        run.current_storyboard_id = storyboard.id


def _storyboard_done(session: Session, run: WorkflowRun) -> bool:
    """A storyboard exists for the current script (a script edit needs a new one)."""
    if run.current_storyboard_id is None:
        return False
    board = session.get_one(Storyboard, run.current_storyboard_id)
    return board.script_id == run.current_script_id


# ----------------------------------------------------------------------- spend gate
def generation_estimate(ctx: WorkflowContext, session: Session, run: WorkflowRun) -> int:
    """Quoted cost of the work `generating` still has to buy (D-045).

    Narration and alignment count only while missing for the current script, and a scene
    counts only while it has no ready visual. A fresh run therefore quotes everything; an
    edited or regenerated one quotes just the outstanding scenes.
    """
    script = session.get_one(Script, run.current_script_id)
    text = full_narration(script.hook, script.body, script.payoff)
    tts = ctx.registry.tts()
    total = 0
    if script.narration_asset_id is None:
        tts_entry = ctx.registry.entry(ProviderCategory.TTS)[1]
        request = media.narration_request(text, voice="default", language=script.language)
        total += ctx.guard.quote(tts_entry.pricing, tts.estimate_usage(request).quantities)
    native = tts.capabilities().features.get("native_word_timestamps")
    if script.alignment_asset_id is None and not native:
        align_entry = ctx.registry.entry(ProviderCategory.TRANSCRIPTION)[1]
        align_usage = ctx.registry.transcription().estimate_usage(
            AlignmentRequest(audio=media.PLACEHOLDER_FRAME, transcript=text)
        )
        total += ctx.guard.quote(align_entry.pricing, align_usage.quantities)
    if run.current_storyboard_id is None:
        return total
    outstanding = session.scalars(
        select(Scene.est_cost_micro_usd)
        .outerjoin(Asset, Asset.id == Scene.asset_id)
        .where(Scene.storyboard_id == run.current_storyboard_id)
        .where(Scene.asset_id.is_(None) | (Asset.status != AssetStatus.READY.value))
    )
    return total + sum(outstanding)


# Each gate outcome (halt, continue, wait) returns where it is decided.
def spend_gate(ctx: WorkflowContext, state: GraphState) -> GraphState:  # noqa: PLR0911
    """Pause for the owner when the generation estimate exceeds the auto-approve limit."""
    run_id = uuid.UUID(state["run_id"])
    allowed = frozenset(
        {RunStatus.STORYBOARDING, RunStatus.AWAITING_SPEND_APPROVAL, RunStatus.GENERATING}
    )
    with ctx.sessions() as session, session.begin():
        run = get_run(session, run_id, for_update=True)
        if RunStatus(run.status) not in allowed:
            return HALT
        if run.status == RunStatus.GENERATING.value:
            # Already through the gate (a resumed or retried run). Every call in
            # `generating` still reserves its own budget, so nothing goes unguarded.
            return CONTINUE
        facts = load_facts(session, run_id)
        estimate = generation_estimate(ctx, session, run)
        run.spend_estimate_micro_usd = estimate
        decision = run.spend_decision
    if decision == SpendDecision.REJECTED.value:
        return HALT
    headroom = min(ctx.guard.remaining(facts.scope).values())
    with ctx.sessions() as session, session.begin():
        attempt_id = start_attempt(session, run_id, WorkflowStep.SPEND_GATE).id
        if estimate > headroom:
            message = (
                f"The generation estimate ({estimate} micro-USD) exceeds the remaining "
                f"budget ({max(0, headroom)} micro-USD)."
            )
            finish_attempt(
                session,
                attempt_id,
                StepStatus.FAILED,
                error_kind=RunStopReason.BUDGET_EXCEEDED.value,
                error_message=message,
            )
            transition_run(
                session,
                run_id,
                RunStatus.BLOCKED,
                error_code=RunStopReason.BUDGET_EXCEEDED.value,
                error_message=message,
            )
            return HALT
        auto = estimate <= facts.approval_policy.spend_auto_approve_micro_usd
        if auto or decision == SpendDecision.APPROVED.value:
            ensure_status(session, run_id, RunStatus.GENERATING)
            finish_attempt(session, attempt_id, StepStatus.SUCCEEDED)
            return CONTINUE
        newly_waiting = get_run(session, run_id).status != RunStatus.AWAITING_SPEND_APPROVAL.value
        ensure_status(session, run_id, RunStatus.AWAITING_SPEND_APPROVAL)
        if newly_waiting:
            append_run_event(
                session,
                run_id,
                RunEventType.SPEND_APPROVAL_REQUIRED,
                {"estimate_micro_usd": estimate},
            )
        finish_attempt(session, attempt_id, StepStatus.SUCCEEDED)
    # Pause here (checkpointed). The owner's decision is recorded in the database first;
    # the resume value is informational and the database stays authoritative.
    interrupt({"run_id": str(run_id), "estimate_micro_usd": estimate})
    with ctx.sessions() as session:
        decided = get_run(session, run_id)
        if decided.spend_decision == SpendDecision.APPROVED.value:
            return CONTINUE
    return HALT


# ------------------------------------------------------------------------ narration
def _narration_done(session: Session, run: WorkflowRun) -> bool:
    return session.get_one(Script, run.current_script_id).narration_asset_id is not None


def _alignment_payload(
    words: tuple[WordTiming, ...] | list[WordTiming], duration_ms: int, source: str
) -> dict[str, Any]:
    return {
        "schema_version": ALIGNMENT_SCHEMA_VERSION,
        "source": source,
        "duration_ms": duration_ms,
        "words": [w.model_dump() for w in words],
    }


def _narrate(ctx: WorkflowContext, facts: RunFacts, attempt_id: uuid.UUID) -> None:
    with ctx.sessions() as session:
        run = get_run(session, facts.run_id)
        script = session.get_one(Script, run.current_script_id)
        script_id, text = script.id, full_narration(script.hook, script.body, script.payoff)
    request = media.narration_request(text, voice=facts.voice, language=facts.language)
    name, entry = ctx.registry.entry(ProviderCategory.TTS)
    upload = calls.media_store(ctx, facts)

    def store(asset_id: uuid.UUID, result: MediaResult) -> calls.StoredMedia:
        # Native word timings are stored before the narration is marked ready: a reused
        # narration (after a crash) has no result to take them from, and re-aligning it
        # would be an extra, unestimated provider call.
        if result.word_timings:
            payload = _alignment_payload(result.word_timings, result.duration_ms or 0, "native")
            _store_alignment(ctx, facts, script_id, payload, provider=name, model=entry.model,
                             tier=entry.tier.value)  # fmt: skip
        return upload(asset_id, result)

    produced = calls.produce_asset(
        ctx, facts, attempt_id, category=ProviderCategory.TTS, adapter=ctx.registry.tts(),
        request=request, kind=AssetKind.NARRATION, key=f"narration:{script_id}",
        store=store, usage_of=lambda r: r.usage.quantities,
        provenance={"step": WorkflowStep.NARRATE.value, "script_id": str(script_id),
                    "voice": facts.voice, "characters": len(text)},
    )  # fmt: skip
    with ctx.sessions() as session, session.begin():
        native = session.scalar(
            select(Asset.id).where(Asset.idempotency_key == f"alignment:{script_id}",
                                   Asset.status == AssetStatus.READY.value)
        )  # fmt: skip
        row = session.get_one(Script, script_id, with_for_update=True)
        row.narration_asset_id = produced.asset.id
        if row.alignment_asset_id is None and native is not None:
            row.alignment_asset_id = native


def _store_alignment(
    ctx: WorkflowContext,
    facts: RunFacts,
    script_id: uuid.UUID,
    payload: dict[str, Any],
    *,
    provider: str,
    model: str | None,
    tier: str,
) -> uuid.UUID:
    """Persist word timings as a JSON object plus an `alignment` asset row (idempotent)."""
    key = f"alignment:{script_id}"
    with ctx.sessions() as session, session.begin():
        asset = session.scalar(select(Asset).where(Asset.idempotency_key == key))
        if asset is not None and asset.status == AssetStatus.READY.value:
            return asset.id
        if asset is None:
            asset = Asset(
                channel_id=facts.channel_id, run_id=facts.run_id,
                kind=AssetKind.ALIGNMENT.value, provider=provider, tier=tier, model=model,
                status=AssetStatus.PENDING.value, idempotency_key=key,
                provenance={"source": payload["source"], "script_id": str(script_id)},
                license=calls.MOCK_LICENSE if tier == "mock" else None,
            )  # fmt: skip
            session.add(asset)
            session.flush()
        asset_id = asset.id
    stored = calls.store_json(ctx, facts, asset_id, payload)
    with ctx.sessions() as session, session.begin():
        row = session.get_one(Asset, asset_id, with_for_update=True)
        row.uri = f"s3://{ctx.storage.bucket}/{stored.key}"
        row.sha256, row.size_bytes = stored.sha256, stored.size_bytes
        row.mime_type, row.duration_ms = stored.mime_type, payload["duration_ms"]
        row.status = AssetStatus.READY.value
    return asset_id


def _alignment_done(session: Session, run: WorkflowRun) -> bool:
    return session.get_one(Script, run.current_script_id).alignment_asset_id is not None


def _align(ctx: WorkflowContext, facts: RunFacts, attempt_id: uuid.UUID) -> None:
    with ctx.sessions() as session:
        run = get_run(session, facts.run_id)
        script = session.get_one(Script, run.current_script_id)
        narration = session.get_one(Asset, script.narration_asset_id)
        session.expunge(narration)
        script_id, text = script.id, full_narration(script.hook, script.body, script.payoff)
    with ctx.scratch() as workdir:
        audio = calls.download_asset(ctx, narration, workdir / "narration.wav")
        produced = calls.produce_asset(
            ctx, facts, attempt_id, category=ProviderCategory.TRANSCRIPTION,
            adapter=ctx.registry.transcription(),
            request=AlignmentRequest(audio=audio, transcript=text, language=facts.language),
            kind=AssetKind.ALIGNMENT, key=f"alignment:{script_id}",
            store=lambda asset_id, result: calls.store_json(
                ctx, facts, asset_id,
                _alignment_payload(result.words, result.duration_ms, "aligner")),
            usage_of=lambda r: r.usage.quantities,
            provenance={"step": WorkflowStep.ALIGN.value, "script_id": str(script_id)},
        )  # fmt: skip
    with ctx.sessions() as session, session.begin():
        session.get_one(
            Script, script_id, with_for_update=True
        ).alignment_asset_id = produced.asset.id


def _retime(ctx: WorkflowContext, facts: RunFacts, attempt_id: uuid.UUID) -> None:
    with ctx.sessions() as session:
        run = get_run(session, facts.run_id)
        script = session.get_one(Script, run.current_script_id)
        alignment_asset = session.get_one(Asset, script.alignment_asset_id)
        session.expunge(alignment_asset)
        storyboard_id = run.current_storyboard_id
    alignment = production.load_alignment(ctx, alignment_asset)
    with ctx.sessions() as session, session.begin():
        scenes = list(
            session.scalars(
                select(Scene).where(Scene.storyboard_id == storyboard_id)
                .order_by(Scene.scene_index).with_for_update()
            )
        )  # fmt: skip
        timings = media.retime_scenes(
            [s.narration for s in scenes], list(alignment.words), alignment.duration_ms
        )
        for scene, timing in zip(scenes, timings, strict=True):
            scene.start_ms, scene.duration_ms = timing.start_ms, timing.duration_ms
        board = session.get_one(Storyboard, storyboard_id, with_for_update=True)
        board.total_duration_ms = sum(t.duration_ms for t in timings)


# -------------------------------------------------------------------------- visuals
def _visuals_done(session: Session, run: WorkflowRun) -> bool:
    pending = session.scalar(
        select(Scene.id)
        .outerjoin(Asset, Asset.id == Scene.asset_id)
        .where(Scene.storyboard_id == run.current_storyboard_id)
        .where((Scene.asset_id.is_(None)) | (Asset.status != AssetStatus.READY.value))
        .limit(1)
    )
    return pending is None


def _visuals(ctx: WorkflowContext, facts: RunFacts, attempt_id: uuid.UUID) -> None:
    with ctx.sessions() as session:
        run = get_run(session, facts.run_id)
        board = session.get_one(Storyboard, run.current_storyboard_id)
        style = str(board.style.get("visual_style") or facts.style or "illustration")
        scenes = [
            (s.id, s.scene_index, s.visual_prompt, s.narration, s.asset_type, s.motion,
             s.duration_ms, s.asset_id, s.variant)
            for s in session.scalars(
                select(Scene).where(Scene.storyboard_id == board.id).order_by(Scene.scene_index)
            )
        ]  # fmt: skip
        ready = {
            a.id
            for a in session.scalars(
                select(Asset).where(
                    Asset.run_id == facts.run_id, Asset.status == AssetStatus.READY.value
                )
            )
        }
    store = calls.media_store(ctx, facts)
    for (
        scene_id,
        index,
        prompt,
        narration,
        asset_type,
        motion,
        duration_ms,
        asset_id,
        variant,
    ) in scenes:
        if asset_id is not None and asset_id in ready:
            continue
        still = calls.produce_asset(
            ctx, facts, attempt_id, category=ProviderCategory.IMAGE, adapter=ctx.registry.image(),
            request=media.still_request(visual_prompt=prompt, style=style, run_seed=facts.seed,
                                        scene_index=index, caption=narration, variant=variant),
            kind=AssetKind.IMAGE, key=f"still:{scene_id}", store=store,
            usage_of=lambda r: r.usage.quantities, scene_index=index,
            provenance={"step": WorkflowStep.VISUALS.value, "scene_id": str(scene_id),
                        "visual_prompt": prompt[:500]},
        )  # fmt: skip
        target = still.asset
        if media.needs_clip(asset_type):
            with ctx.scratch() as workdir:
                frame = calls.download_asset(ctx, still.asset, workdir / "first_frame.png")
                clip = calls.produce_asset(
                    ctx, facts, attempt_id, category=ProviderCategory.VIDEO,
                    adapter=ctx.registry.video(),
                    request=media.clip_request(
                        visual_prompt=prompt, first_frame_path=frame, duration_ms=duration_ms,
                        run_seed=facts.seed, scene_index=index, motion=motion or "static",
                        variant=variant),
                    kind=AssetKind.VIDEO, key=f"clip:{scene_id}", store=store,
                    usage_of=lambda r: r.usage.quantities, scene_index=index,
                    provenance={"step": WorkflowStep.VISUALS.value, "scene_id": str(scene_id),
                                "first_frame_asset_id": str(still.asset.id)},
                )  # fmt: skip
            target = clip.asset
        with ctx.sessions() as session, session.begin():
            session.get_one(Scene, scene_id, with_for_update=True).asset_id = target.id


# ---------------------------------------------------------------------- review gate
def review_gate(ctx: WorkflowContext, state: GraphState) -> GraphState:
    """After quality review: wait for the owner's publish approval, or block on a fail."""
    run_id = uuid.UUID(state["run_id"])
    with ctx.sessions() as session, session.begin():
        run = get_run(session, run_id, for_update=True)
        if RunStatus(run.status) != RunStatus.QUALITY_REVIEW:
            return HALT
        render = session.get(Render, run.current_render_id) if run.current_render_id else None
        report = (render.qa_report if render else None) or {}
        verdict = report.get("verdict")
        if verdict == QAVerdict.FAIL.value:
            failed = [c["message"] for c in report.get("checks", []) if c["status"] == "fail"]
            transition_run(
                session, run_id, RunStatus.BLOCKED, error_code=RunStopReason.QA_FAILED.value,
                error_message="Quality review failed: " + " ".join(failed[:5]),
            )  # fmt: skip
        elif verdict in {QAVerdict.PASS.value, QAVerdict.WARN.value}:
            transition_run(session, run_id, RunStatus.AWAITING_PUBLISH_APPROVAL)
        else:
            transition_run(
                session, run_id, RunStatus.FAILED, error_code=RunStopReason.INTERNAL_ERROR.value,
                error_message="Quality review finished without a report.",
            )  # fmt: skip
    return HALT


_PIPELINE = frozenset({RunStatus.GENERATING})
STEPS: dict[WorkflowStep, dict[str, Any]] = {
    WorkflowStep.RESEARCH: {
        "status": RunStatus.RESEARCHING, "enter_from": frozenset({RunStatus.QUEUED}),
        "body": _research, "done": _research_done,
    },
    WorkflowStep.SCRIPT: {
        "status": RunStatus.SCRIPTING, "enter_from": frozenset({RunStatus.RESEARCHING}),
        "body": _script, "done": lambda s, r: r.current_script_id is not None,
    },
    WorkflowStep.STORYBOARD: {
        "status": RunStatus.STORYBOARDING, "enter_from": frozenset({RunStatus.SCRIPTING}),
        "body": _storyboard, "done": _storyboard_done,
    },
    WorkflowStep.NARRATE: {
        "status": RunStatus.GENERATING, "enter_from": _PIPELINE,
        "body": _narrate, "done": _narration_done,
    },
    WorkflowStep.ALIGN: {
        "status": RunStatus.GENERATING, "enter_from": _PIPELINE,
        "body": _align, "done": _alignment_done,
    },
    WorkflowStep.RETIME: {
        "status": RunStatus.GENERATING, "enter_from": _PIPELINE, "body": _retime, "done": None,
    },
    WorkflowStep.VISUALS: {
        "status": RunStatus.GENERATING, "enter_from": _PIPELINE,
        "body": _visuals, "done": _visuals_done,
    },
    WorkflowStep.RENDER: {
        "status": RunStatus.RENDERING, "enter_from": frozenset({RunStatus.GENERATING}),
        "body": production.render_step, "done": production.render_done,
    },
    WorkflowStep.QA: {
        "status": RunStatus.QUALITY_REVIEW, "enter_from": frozenset({RunStatus.RENDERING}),
        "body": production.qa_step, "done": production.qa_done,
    },
}  # fmt: skip
