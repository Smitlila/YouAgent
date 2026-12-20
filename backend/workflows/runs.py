"""Run and step-attempt persistence: guarded status transitions and attempt bookkeeping.

All status changes go through `transition_run`, which validates against the state machine
and then performs `UPDATE … WHERE id = :id AND status = :current`. If another writer moved
the run first, no row matches and the caller gets a `ConflictError` instead of silently
overwriting the newer state.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from backend.core.clock import utcnow
from backend.core.errors import ConflictError, NotFoundError
from backend.db.models import StepAttempt, WorkflowRun
from backend.domain.enums import RunStatus, StepStatus, WorkflowStep
from backend.workflows.events import RunEventType, append_run_event
from backend.workflows.state_machine import TERMINAL, require_transition

_STOPPED = frozenset({RunStatus.FAILED, RunStatus.BLOCKED, RunStatus.CANCELED})
INTERRUPTED = "interrupted"


def get_run(session: Session, run_id: uuid.UUID, *, for_update: bool = False) -> WorkflowRun:
    # populate_existing: always the database's current values, never a stale identity-map copy.
    query = (
        select(WorkflowRun)
        .where(WorkflowRun.id == run_id)
        .execution_options(populate_existing=True)
    )
    if for_update:
        query = query.with_for_update()
    run = session.scalars(query).one_or_none()
    if run is None:
        raise NotFoundError("Run not found.", details={"run_id": str(run_id)})
    return run


def lock_run_first(session: Session, run_id: uuid.UUID) -> WorkflowRun:
    """Lock the run row at the START of a transaction that will insert rows referencing it.

    Inserting a child row takes Postgres's FOR KEY SHARE lock on the run; asking for FOR
    UPDATE only afterwards deadlocks against a concurrent cancel (which locks the run first).
    Every writer locks the run first, so they queue instead of deadlocking.
    """
    return get_run(session, run_id, for_update=True)


def transition_run(
    session: Session,
    run_id: uuid.UUID,
    target: RunStatus,
    *,
    expected: RunStatus | None = None,
    error_code: str | None = None,
    error_message: str | None = None,
) -> WorkflowRun:
    """Move a run to `target` if the state machine allows it and nobody moved it first."""
    run = get_run(session, run_id)
    current = RunStatus(run.status)
    if expected is not None and current != expected:
        raise ConflictError(
            "The run changed state concurrently.",
            details={"expected": expected.value, "actual": current.value},
        )
    require_transition(current, target)
    now = utcnow()
    values: dict[str, Any] = {"status": target.value, "updated_at": now}
    if target in _STOPPED:
        values["error_code"] = error_code
        values["error_message"] = (error_message or "")[:2000] or None
    else:
        values["error_code"] = None
        values["error_message"] = None
    if current == RunStatus.QUEUED and run.started_at is None:
        values["started_at"] = now
    if target == RunStatus.CANCELED:
        values["canceled_at"] = now
    if target in TERMINAL or target in _STOPPED:
        values["finished_at"] = now
    else:
        values["finished_at"] = None
    moved = session.execute(
        update(WorkflowRun)
        .where(WorkflowRun.id == run_id, WorkflowRun.status == current.value)
        .values(**values)
        .returning(WorkflowRun.id)
    ).first()
    if moved is None:
        raise ConflictError("The run changed state concurrently.", details={"run_id": str(run_id)})
    session.refresh(run)
    data: dict[str, Any] = {"from": current.value, "to": target.value}
    if error_code:
        data["reason"] = error_code
    append_run_event(session, run_id, RunEventType.STATUS_CHANGED, data)
    return run


def ensure_status(session: Session, run_id: uuid.UUID, target: RunStatus) -> WorkflowRun:
    """Idempotent transition: a no-op when the run is already in `target`."""
    run = get_run(session, run_id)
    if RunStatus(run.status) == target:
        return run
    return transition_run(session, run_id, target)


def set_current_step(session: Session, run_id: uuid.UUID, step: str | None) -> None:
    session.execute(
        update(WorkflowRun)
        .where(WorkflowRun.id == run_id)
        .values(current_step=step, updated_at=utcnow())
    )


# --------------------------------------------------------------------------- attempts
def start_attempt(session: Session, run_id: uuid.UUID, step: WorkflowStep) -> StepAttempt:
    """Open the next attempt for a step. Callers hold the run's execution lock."""
    last = session.scalar(
        select(func.max(StepAttempt.attempt)).where(
            StepAttempt.run_id == run_id, StepAttempt.step == step.value
        )
    )
    attempt = StepAttempt(
        run_id=run_id,
        step=step.value,
        attempt=(last or 0) + 1,
        status=StepStatus.RUNNING.value,
        started_at=utcnow(),
    )
    session.add(attempt)
    session.flush()
    set_current_step(session, run_id, step.value)
    append_run_event(
        session, run_id, RunEventType.STEP_STARTED, {"step": step.value, "attempt": attempt.attempt}
    )
    return attempt


def finish_attempt(
    session: Session,
    attempt_id: uuid.UUID,
    status: StepStatus,
    *,
    error_kind: str | None = None,
    error_message: str | None = None,
) -> StepAttempt:
    attempt = session.get_one(StepAttempt, attempt_id, with_for_update=True)
    attempt.status = status.value
    attempt.finished_at = utcnow()
    attempt.error_kind = error_kind
    attempt.error_message = (error_message or "")[:2000] or None
    session.flush()
    event = {
        StepStatus.SUCCEEDED: RunEventType.STEP_SUCCEEDED,
        StepStatus.FAILED: RunEventType.STEP_FAILED,
        StepStatus.SKIPPED: RunEventType.STEP_SKIPPED,
    }.get(status)
    if event is not None:
        data: dict[str, Any] = {"step": attempt.step, "attempt": attempt.attempt}
        if error_kind:
            data["error_kind"] = error_kind
        if status == StepStatus.SUCCEEDED:
            data["cost_micro_usd"] = attempt.cost_micro_usd
        append_run_event(session, attempt.run_id, event, data)
    return attempt


def record_attempt_usage(
    session: Session,
    attempt_id: uuid.UUID,
    *,
    cost_micro_usd: int = 0,
    provider_job: Mapping[str, str] | None = None,
) -> None:
    """Add cost and provider job IDs to an attempt (persisted before polling, D-008)."""
    attempt = session.get_one(StepAttempt, attempt_id, with_for_update=True)
    attempt.cost_micro_usd += cost_micro_usd
    if provider_job:
        attempt.provider_job_ids = {**attempt.provider_job_ids, **provider_job}
    session.flush()


def close_interrupted_attempts(
    session: Session,
    run_id: uuid.UUID,
    *,
    message: str = "The worker stopped before this attempt finished.",
) -> int:
    """Mark attempts left `running` by a dead or failed worker as failed (`interrupted`).

    Only safe while holding the run's execution lock: then no live worker owns them.
    """
    closed = session.execute(
        update(StepAttempt)
        .where(StepAttempt.run_id == run_id, StepAttempt.status == StepStatus.RUNNING.value)
        .values(
            status=StepStatus.FAILED.value,
            finished_at=utcnow(),
            error_kind=INTERRUPTED,
            error_message=message,
        )
        .returning(StepAttempt.step, StepAttempt.attempt)
    ).all()
    for step, attempt in closed:
        append_run_event(
            session,
            run_id,
            RunEventType.STEP_FAILED,
            {"step": step, "attempt": attempt, "error_kind": INTERRUPTED},
        )
    return len(closed)


def failed_attempt_count(
    session: Session, run_id: uuid.UUID, step: WorkflowStep, *, since: datetime | None = None
) -> int:
    """Failed attempts of a step; with `since`, only those started after it (a retry)."""
    query = (
        select(func.count())
        .select_from(StepAttempt)
        .where(
            StepAttempt.run_id == run_id,
            StepAttempt.step == step.value,
            StepAttempt.status == StepStatus.FAILED.value,
        )
    )
    if since is not None:
        query = query.where(StepAttempt.started_at > since)
    return int(session.scalar(query) or 0)
