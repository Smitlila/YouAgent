"""Owner-facing run operations and the stalled-run recovery sweep.

- `decide_spend`: the owner approves or rejects a paused run's generation estimate. The
  decision is recorded and the status changed in one transaction, together with an audit
  entry and (on approval) the outbox event that resumes the graph. Reject → `canceled`.
- `recover_stalled_runs`: beat-scheduled. A run in a processing state whose execution lock
  is free (no live worker), with no undelivered start event, and unchanged for
  `workflow_stall_after_s` lost its worker mid-step; it gets a fresh start event. Nodes
  are idempotent, so the run resumes from its last checkpoint without redoing work.
"""

from __future__ import annotations

import uuid
from datetime import timedelta

from sqlalchemy import and_, exists, or_, select
from sqlalchemy.orm import Session
from sqlalchemy.sql.expression import Exists

from backend.core.clock import utcnow
from backend.core.correlation import get_correlation_id
from backend.core.errors import ConflictError
from backend.core.logging import get_logger
from backend.db.locks import try_advisory_xact_lock
from backend.db.models import AuditEvent, OutboxEvent, WorkflowRun
from backend.domain.enums import (
    ActorType,
    OutboxStatus,
    RunStatus,
    RunStopReason,
    SpendDecision,
)
from backend.workers.outbox import WORKFLOW_TOPICS, add_outbox_event
from backend.workflows.events import RunEventType, append_run_event
from backend.workflows.executor import run_lock_name
from backend.workflows.runs import get_run, transition_run
from backend.workflows.state_machine import PROCESSING

log = get_logger(__name__)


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
