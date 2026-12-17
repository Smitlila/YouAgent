"""Briefs, runs, the live event stream and run actions (cancel, retry, spend decision)."""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import asdict
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Request, Response, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from backend.agents.orchestrator import create_brief
from backend.core.errors import ValidationFailedError
from backend.db.audit import record_audit
from backend.db.models import Brief, ChannelProfile, RunEvent, StepAttempt, WorkflowRun
from backend.domain.brief import ApprovalPolicy, ProductionBrief
from backend.domain.enums import RunStatus, RunStopReason
from backend.workers.outbox import add_outbox_event
from backend.workflows import service
from backend.workflows.edits import AFTER_RENDER, RECOVERABLE
from backend.workflows.events import RunEventType, append_run_event, list_run_events
from backend.workflows.state_machine import PROCESSING, can_transition
from youagent_api.access import check_channel, my_channel_ids, owned_brief, owned_run
from youagent_api.constants import API_PREFIX
from youagent_api.deps import (
    DbDep,
    IdempotencyKeyHeader,
    OwnerDep,
    SettingsDep,
    StateDep,
    idempotent,
)
from youagent_api.dto.runs import (
    BriefCreate,
    BriefCreated,
    BriefOut,
    CancelOut,
    InFlightCallOut,
    RunCreate,
    RunDetail,
    RunOut,
    SpendDecisionIn,
    StepAttemptOut,
)
from youagent_api.pagination import CursorQuery, LimitQuery, Page, paginate
from youagent_api.routers._common import commit, errors

router = APIRouter(prefix=API_PREFIX, tags=["runs"])


def run_actions(run: WorkflowRun) -> list[str]:
    current = RunStatus(run.status)
    actions = []
    if can_transition(current, RunStatus.CANCELED):
        actions.append("cancel")
    if current in RECOVERABLE and run.error_code != RunStopReason.AMBIGUOUS_PAID_OUTCOME.value:
        actions.extend(["retry", "edit_script", "edit_storyboard"])
    if current == RunStatus.AWAITING_SPEND_APPROVAL:
        actions.append("approve_spend")
    if current in AFTER_RENDER:
        actions.extend(["edit_script", "edit_storyboard", "regenerate_scene", "edit_metadata"])
    if current == RunStatus.AWAITING_PUBLISH_APPROVAL:
        actions.append("approve")
    if current in {RunStatus.APPROVED, RunStatus.SCHEDULED}:
        actions.append("publish")
    return list(dict.fromkeys(actions))


# ------------------------------------------------------------------------------ briefs
@router.post(
    "/briefs",
    response_model=BriefCreated,
    status_code=status.HTTP_201_CREATED,
    responses=errors(404, 409, 422),
    summary="Create a brief and start its runs",
)
def create_brief_route(
    *,
    body: BriefCreate,
    request: Request,
    request_key: IdempotencyKeyHeader = None,
    auth: OwnerDep,
    db: DbDep,
    settings: SettingsDep,
    state: StateDep,
) -> Response | BriefCreated:
    slot = idempotent(
        request, db, auth, settings, key=request_key, body=body.model_dump(mode="json")
    )
    if slot.replay is not None:
        return slot.replay
    check_channel(db, body.channel_id, auth.user.id)
    profile = db.scalar(select(ChannelProfile).where(ChannelProfile.channel_id == body.channel_id))
    policy = body.approval_policy or ApprovalPolicy.model_validate(
        profile.approval_policy if profile else {}
    )
    brief = ProductionBrief(
        channel_id=body.channel_id,
        prompt=body.prompt,
        niche=body.niche,
        language=body.language or (profile.language if profile else "en"),
        target_seconds=body.target_seconds or (profile.target_seconds if profile else 45),
        count=body.count,
        style=body.style,
        budget_limit_micro_usd=body.budget_limit_micro_usd,
        deadline=body.deadline,
        approval_policy=policy,
    )
    created = create_brief(db, owner_id=auth.user.id, brief=brief)
    db.flush()
    for row in (created.brief, *created.runs):
        db.refresh(row)
    out = BriefCreated(
        brief=BriefOut.model_validate(created.brief),
        runs=[RunOut.model_validate(r) for r in created.runs],
    )
    slot.complete(status.HTTP_201_CREATED, out.model_dump(mode="json"))
    commit(db, state)
    return out


# -------------------------------------------------------------------------------- runs
@router.get(
    "/runs",
    response_model=Page[RunOut],
    responses=errors(422),
    summary="The run queue, newest first",
)
def list_runs(
    *,
    auth: OwnerDep,
    db: DbDep,
    limit: LimitQuery = 20,
    cursor: CursorQuery = None,
    run_status: Annotated[list[RunStatus] | None, Query(alias="status")] = None,
    channel_id: uuid.UUID | None = None,
    brief_id: uuid.UUID | None = None,
) -> Page[RunOut]:
    query = select(WorkflowRun).where(WorkflowRun.channel_id.in_(my_channel_ids(auth.user.id)))
    if run_status:
        query = query.where(WorkflowRun.status.in_([s.value for s in run_status]))
    if channel_id is not None:
        query = query.where(WorkflowRun.channel_id == channel_id)
    if brief_id is not None:
        query = query.where(WorkflowRun.brief_id == brief_id)
    return paginate(
        db, query, WorkflowRun.id, limit=limit, cursor=cursor, convert=RunOut.model_validate
    )


@router.post(
    "/runs",
    response_model=RunOut,
    status_code=status.HTTP_201_CREATED,
    responses=errors(404, 409, 422),
    summary="Start another run for a brief",
)
def create_run(
    *,
    body: RunCreate,
    request: Request,
    request_key: IdempotencyKeyHeader = None,
    auth: OwnerDep,
    db: DbDep,
    settings: SettingsDep,
    state: StateDep,
) -> Response | RunOut:
    slot = idempotent(
        request, db, auth, settings, key=request_key, body=body.model_dump(mode="json")
    )
    if slot.replay is not None:
        return slot.replay
    brief = owned_brief(db, body.brief_id, auth.user.id)
    db.refresh(brief, with_for_update=True)  # serializes sequence numbers per brief
    last = db.scalar(select(func.max(WorkflowRun.sequence)).where(WorkflowRun.brief_id == brief.id))
    run = WorkflowRun(
        brief_id=brief.id,
        channel_id=brief.channel_id,
        sequence=(last or 0) + 1,
        status=RunStatus.QUEUED.value,
    )
    db.add(run)
    db.flush()
    append_run_event(
        db, run.id, RunEventType.CREATED, {"brief_id": str(brief.id), "sequence": run.sequence}
    )
    add_outbox_event(db, "workflow.advance", {"run_id": str(run.id)})
    record_audit(
        db,
        actor_id=auth.user.id,
        action="run.created",
        target_type="workflow_run",
        target_id=run.id,
        summary=f"brief {brief.id} #{run.sequence}",
    )
    db.flush()
    db.refresh(run)
    out = RunOut.model_validate(run)
    slot.complete(status.HTTP_201_CREATED, out.model_dump(mode="json"))
    commit(db, state)
    return out


@router.get(
    "/runs/{run_id}",
    response_model=RunDetail,
    responses=errors(404),
    summary="A run with its brief, step attempts and available actions",
)
def get_run_detail(run_id: uuid.UUID, auth: OwnerDep, db: DbDep) -> RunDetail:
    run = owned_run(db, run_id, auth.user.id)
    attempts = db.scalars(
        select(StepAttempt).where(StepAttempt.run_id == run.id).order_by(StepAttempt.started_at)
    ).all()
    return RunDetail(
        **RunOut.model_validate(run).model_dump(),
        brief=BriefOut.model_validate(db.get_one(Brief, run.brief_id)),
        attempts=[StepAttemptOut.model_validate(a) for a in attempts],
        actions=run_actions(run),
    )


@router.post(
    "/runs/{run_id}/cancel",
    response_model=CancelOut,
    responses=errors(404, 409),
    summary="Cancel a run (lists paid calls already in flight)",
)
def cancel(
    *,
    run_id: uuid.UUID,
    request: Request,
    request_key: IdempotencyKeyHeader = None,
    auth: OwnerDep,
    db: DbDep,
    settings: SettingsDep,
    state: StateDep,
) -> Response | CancelOut:
    slot = idempotent(request, db, auth, settings, key=request_key, body={})
    if slot.replay is not None:
        return slot.replay
    owned_run(db, run_id, auth.user.id)
    result = service.cancel_run(db, run_id, actor_id=auth.user.id)
    db.flush()
    db.refresh(result.run)
    out = CancelOut(
        run=RunOut.model_validate(result.run),
        in_flight=[InFlightCallOut.model_validate(asdict(call)) for call in result.in_flight],
    )
    slot.complete(status.HTTP_200_OK, out.model_dump(mode="json"))
    commit(db, state)
    return out


@router.post(
    "/runs/{run_id}/retry",
    response_model=RunOut,
    responses=errors(404, 409),
    summary="Resume a failed or blocked run from its last checkpoint",
)
def retry(
    *,
    run_id: uuid.UUID,
    request: Request,
    request_key: IdempotencyKeyHeader = None,
    auth: OwnerDep,
    db: DbDep,
    settings: SettingsDep,
    state: StateDep,
) -> Response | RunOut:
    slot = idempotent(request, db, auth, settings, key=request_key, body={})
    if slot.replay is not None:
        return slot.replay
    owned_run(db, run_id, auth.user.id)
    run = service.retry_run(db, run_id, actor_id=auth.user.id)
    db.flush()
    db.refresh(run)
    out = RunOut.model_validate(run)
    slot.complete(status.HTTP_200_OK, out.model_dump(mode="json"))
    commit(db, state)
    return out


@router.post(
    "/runs/{run_id}/approve-spend",
    response_model=RunOut,
    responses=errors(404, 409, 422),
    summary="Approve or reject a spend estimate",
)
def approve_spend(
    *,
    run_id: uuid.UUID,
    body: SpendDecisionIn,
    request: Request,
    request_key: IdempotencyKeyHeader = None,
    auth: OwnerDep,
    db: DbDep,
    settings: SettingsDep,
    state: StateDep,
) -> Response | RunOut:
    slot = idempotent(
        request, db, auth, settings, key=request_key, body=body.model_dump(mode="json")
    )
    if slot.replay is not None:
        return slot.replay
    owned_run(db, run_id, auth.user.id)
    run = service.decide_spend(db, run_id, approver_id=auth.user.id, approve=body.approve)
    db.flush()
    db.refresh(run)
    out = RunOut.model_validate(run)
    slot.complete(status.HTTP_200_OK, out.model_dump(mode="json"))
    commit(db, state)
    return out


# --------------------------------------------------------------------------------- SSE
def _owned_run_id(run_id: uuid.UUID, auth: OwnerDep, db: DbDep) -> uuid.UUID:
    owned = owned_run(db, run_id, auth.user.id).id
    # A stream lasts minutes: hand the request's connection back to the pool now; the
    # stream polls with short-lived sessions of its own.
    db.close()
    return owned


def _poll(
    sessions: sessionmaker[Session], run_id: uuid.UUID, after: int
) -> tuple[list[RunEvent], RunStatus]:
    with sessions() as session:
        events = list(list_run_events(session, run_id, after_seq=after, limit=200))
        current = session.scalars(select(WorkflowRun.status).where(WorkflowRun.id == run_id)).one()
        session.expunge_all()
        return events, RunStatus(current)


def sse_frame(event: RunEvent) -> str:
    payload = json.dumps(
        {
            "seq": event.seq,
            "type": event.type,
            "data": event.data,
            "created_at": event.created_at.isoformat(),
        },
        separators=(",", ":"),
    )
    return f"id: {event.seq}\nevent: {event.type}\ndata: {payload}\n\n"


@router.get(
    "/runs/{run_id}/events",
    response_class=StreamingResponse,
    responses={
        200: {
            "content": {"text/event-stream": {}},
            "description": "Server-sent events, one per run event, in `seq` order.",
        },
        **errors(404, 422),
    },
    summary="Live run events (SSE; resume with Last-Event-ID)",
)
async def run_events(
    request: Request,
    run_id: Annotated[uuid.UUID, Depends(_owned_run_id)],
    state: StateDep,
    last_event_id: Annotated[str | None, Header(alias="Last-Event-ID")] = None,
    after: Annotated[int | None, Query(ge=0, description="Resume after this seq.")] = None,
) -> StreamingResponse:
    """Replays events after the cursor, then follows new ones.

    The stream closes once it is caught up and the run is no longer processing (waiting for
    the owner, or finished), or after `sse_max_stream_s`; reconnect with `Last-Event-ID`.
    """
    start = after or 0
    if last_event_id is not None:
        if not last_event_id.isdigit() or len(last_event_id) > 12:
            raise ValidationFailedError("Last-Event-ID must be an event seq number.")
        start = int(last_event_id)
    settings = state.settings

    async def stream() -> AsyncIterator[str]:
        cursor = start
        yield f"retry: {int(settings.sse_poll_interval_s * 3000)}\n\n"
        deadline = time.monotonic() + settings.sse_max_stream_s
        last_sent = time.monotonic()
        while time.monotonic() < deadline:
            if await request.is_disconnected():
                return
            events, current = await run_in_threadpool(_poll, state.session_factory, run_id, cursor)
            for event in events:
                cursor = event.seq
                yield sse_frame(event)
            if events:
                last_sent = time.monotonic()
                continue
            if current not in PROCESSING:
                yield f"event: stream.end\ndata: {json.dumps({'status': current.value})}\n\n"
                return
            if time.monotonic() - last_sent >= settings.sse_heartbeat_s:
                yield ": keepalive\n\n"
                last_sent = time.monotonic()
            await asyncio.sleep(settings.sse_poll_interval_s)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )
