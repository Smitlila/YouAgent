"""Owner-facing run operations and the stalled-run recovery sweep.

- `decide_spend`: the owner approves or rejects a paused run's generation estimate. The
  decision is recorded and the status changed in one transaction, together with an audit
  entry and (on approval) the outbox event that resumes the graph. Reject → `canceled`.
- `retry_run`: a failed or blocked run resumes at the stage of the step that stopped it,
  with a fresh allowance of step attempts. Finished steps are skipped (idempotent nodes).
- `cancel_run`: stops a run and lists the paid calls still in flight, which may be charged
  anyway (spec §09: disclose non-refundable in-flight calls).
- `recover_stalled_runs`: beat-scheduled. A run in a processing state whose execution lock
  is free (no live worker), with no undelivered start event, and unchanged for
  `workflow_stall_after_s` lost its worker mid-step; it gets a fresh start event. Nodes
  are idempotent, so the run resumes from its last checkpoint without redoing work.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import and_, exists, or_, select
from sqlalchemy.orm import Session
from sqlalchemy.sql.expression import Exists

from backend.core.clock import utcnow
from backend.core.correlation import get_correlation_id
from backend.core.errors import ConflictError, InvalidTransitionError
from backend.core.logging import get_logger
from backend.db.audit import record_audit
from backend.db.locks import try_advisory_xact_lock
from backend.db.models import Asset, AuditEvent, BudgetReservation, OutboxEvent, WorkflowRun
from backend.domain.enums import (
    ActorType,
    AssetStatus,
    OutboxStatus,
    ReservationStatus,
    RunStatus,
    RunStopReason,
    SpendDecision,
    WorkflowStep,
)
from backend.workers.outbox import WORKFLOW_TOPICS, add_outbox_event
from backend.workflows.events import RunEventType, append_run_event
from backend.workflows.executor import run_lock_name
from backend.workflows.runs import get_run, transition_run
from backend.workflows.state_machine import PROCESSING, can_transition

log = get_logger(__name__)

# The stage a retry resumes at, by the step that was running when the run stopped.
STEP_STAGE: dict[str, RunStatus] = {
    WorkflowStep.RESEARCH.value: RunStatus.RESEARCHING,
    WorkflowStep.SCRIPT.value: RunStatus.SCRIPTING,
    WorkflowStep.STORYBOARD.value: RunStatus.STORYBOARDING,
    # The spend gate re-quotes from `storyboarding` (budget may have changed).
    WorkflowStep.SPEND_GATE.value: RunStatus.STORYBOARDING,
    WorkflowStep.NARRATE.value: RunStatus.GENERATING,
    WorkflowStep.ALIGN.value: RunStatus.GENERATING,
    WorkflowStep.RETIME.value: RunStatus.GENERATING,
    WorkflowStep.VISUALS.value: RunStatus.GENERATING,
    WorkflowStep.RENDER.value: RunStatus.RENDERING,
    WorkflowStep.QA.value: RunStatus.QUALITY_REVIEW,
}
_NOT_RETRYABLE = {
    RunStopReason.AMBIGUOUS_PAID_OUTCOME.value: (
        "A paid call has an unknown outcome; it must be reconciled before a retry, so it "
        "is never paid twice (paid providers and reconciliation arrive in M4)."
    ),
}


def retry_run(session: Session, run_id: uuid.UUID, *, actor_id: uuid.UUID) -> WorkflowRun:
    """Resume a failed or blocked run from its last checkpoint (caller commits)."""
    run = get_run(session, run_id, for_update=True)
    status = RunStatus(run.status)
    if status not in {RunStatus.FAILED, RunStatus.BLOCKED}:
        raise InvalidTransitionError(
            "Only a failed or blocked run can be retried.", details={"status": run.status}
        )
    if run.error_code in _NOT_RETRYABLE:
        raise ConflictError(_NOT_RETRYABLE[run.error_code], details={"reason": run.error_code})
    target = STEP_STAGE.get(run.current_step or "", RunStatus.RESEARCHING)
    previous = run.error_code
    run.last_retry_at = utcnow()
    session.flush()
    transition_run(session, run_id, target, expected=status)
    append_run_event(session, run_id, RunEventType.RETRIED,
                     {"from": status.value, "to": target.value, "reason": previous})  # fmt: skip
    record_audit(
        session,
        actor_id=actor_id,
        action="run.retried",
        target_type="workflow_run",
        target_id=run_id,
        summary=f"{status.value} -> {target.value}",
    )
    add_outbox_event(session, "workflow.advance", {"run_id": str(run_id)})
    return run


@dataclass(frozen=True, slots=True)
class InFlightCall:
    provider: str
    model: str | None
    reserved_micro_usd: int
    external_job_id: str | None
    status: str


@dataclass(frozen=True, slots=True)
class CancelResult:
    run: WorkflowRun
    in_flight: tuple[InFlightCall, ...]


def cancel_run(session: Session, run_id: uuid.UUID, *, actor_id: uuid.UUID) -> CancelResult:
    """Cancel a run; report paid calls that are still open and may be charged anyway."""
    run = get_run(session, run_id, for_update=True)
    status = RunStatus(run.status)
    if not can_transition(status, RunStatus.CANCELED):
        raise InvalidTransitionError(
            f"A run that is {status.value} cannot be canceled.", details={"status": run.status}
        )
    open_holds = session.scalars(
        select(BudgetReservation).where(
            BudgetReservation.run_id == run_id,
            BudgetReservation.status.in_(
                [ReservationStatus.RESERVED.value, ReservationStatus.UNKNOWN.value]
            ),
        )
    ).all()
    pending_jobs = session.scalars(
        select(Asset).where(
            Asset.run_id == run_id,
            Asset.status == AssetStatus.PENDING.value,
            Asset.external_job_id.is_not(None),
        )
    ).all()
    in_flight = [
        InFlightCall(h.provider, h.model, h.estimate_micro_usd, h.external_job_id, h.status)
        for h in open_holds
    ]
    known_jobs = {h.external_job_id for h in open_holds if h.external_job_id}
    in_flight += [
        InFlightCall(a.provider, a.model, 0, a.external_job_id, "submitted")
        for a in pending_jobs
        if a.external_job_id not in known_jobs
    ]
    from backend.publishing.approvals import invalidate_run_approvals  # noqa: PLC0415 - cycle

    invalidate_run_approvals(session, run_id, reason="run canceled")
    transition_run(
        session, run_id, RunStatus.CANCELED, expected=status,
        error_code=RunStopReason.OWNER_CANCELED.value,
        error_message="Canceled by the owner.",
    )  # fmt: skip
    record_audit(
        session,
        actor_id=actor_id,
        action="run.canceled",
        target_type="workflow_run",
        target_id=run_id,
        summary=f"from {status.value}; {len(in_flight)} paid call(s) in flight",
    )
    return CancelResult(run=run, in_flight=tuple(in_flight))


def decide_spend(
    session: Session, run_id: uuid.UUID, *, approver_id: uuid.UUID, approve: bool
) -> WorkflowRun:
    """Record the owner's spend decision in the caller's transaction (caller commits)."""
    run = get_run(session, run_id, for_update=True)
    if run.status != RunStatus.AWAITING_SPEND_APPROVAL.value:
        raise ConflictError(
            "This run is not waiting for a spend decision.", details={"status": run.status}
        )
    decision = SpendDecision.APPROVED if approve else SpendDecision.REJECTED
    run.spend_decision = decision.value
    run.spend_decided_at = utcnow()
    run.spend_decided_by_id = approver_id
    session.flush()
    target = RunStatus.GENERATING if approve else RunStatus.CANCELED
    transition_run(
        session, run_id, target, expected=RunStatus.AWAITING_SPEND_APPROVAL,
        error_code=None if approve else RunStopReason.SPEND_REJECTED.value,
        error_message=None if approve else "The owner rejected the spend estimate.",
    )  # fmt: skip
    append_run_event(
        session,
        run_id,
        RunEventType.SPEND_DECIDED,
        {"decision": decision.value, "estimate_micro_usd": run.spend_estimate_micro_usd},
    )
    session.add(
        AuditEvent(
            actor_type=ActorType.USER.value,
            actor_user_id=approver_id,
            action=f"run.spend_{decision.value}",
            target_type="workflow_run",
            target_id=run_id,
            summary=f"estimate {run.spend_estimate_micro_usd} micro-USD",
            correlation_id=get_correlation_id(),
        )
    )
    if approve:
        add_outbox_event(
            session, "workflow.advance", {"run_id": str(run_id), "decision": decision.value}
        )
    return run


def _undelivered_event_exists(run_id: uuid.UUID) -> Exists:
    return exists().where(
        OutboxEvent.topic.in_(WORKFLOW_TOPICS),
        OutboxEvent.payload["run_id"].astext == str(run_id),
        or_(
            OutboxEvent.status == OutboxStatus.PENDING.value,
            and_(
                OutboxEvent.status == OutboxStatus.DISPATCHED.value,
                OutboxEvent.consumed_at.is_(None),
            ),
        ),
    )


def recover_stalled_runs(session: Session, *, stall_after: timedelta, limit: int = 50) -> int:
    """Re-start processing runs that lost their worker. Caller owns the transaction."""
    cutoff = utcnow() - stall_after
    candidates = session.scalars(
        select(WorkflowRun.id)
        .where(
            WorkflowRun.status.in_([s.value for s in PROCESSING]),
            WorkflowRun.updated_at < cutoff,
        )
        .order_by(WorkflowRun.updated_at)
        .limit(limit)
    ).all()
    recovered = 0
    for run_id in candidates:
        if session.scalar(select(_undelivered_event_exists(run_id))):
            continue
        # The executor holds this lock for as long as it works on the run; if we can take
        # it, no live worker owns the run. Released when this transaction ends.
        if not try_advisory_xact_lock(session, run_lock_name(run_id)):
            continue
        add_outbox_event(session, "workflow.advance", {"run_id": str(run_id)})
        recovered += 1
        log.warning("run_recovered", run_id=str(run_id))
    return recovered
