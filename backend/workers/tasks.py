"""Celery tasks. Every task is idempotent and binds the caller's correlation ID."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

import structlog
from billiard.einfo import ExceptionInfo
from celery import Task
from sqlalchemy.exc import OperationalError, SQLAlchemyError

from backend.core.correlation import bound_correlation_id
from backend.core.logging import get_logger
from backend.core.settings import get_settings
from backend.db.locks import try_advisory_xact_lock
from backend.db.models import AuditEvent
from backend.domain.enums import ActorType
from backend.workers import runtime
from backend.workers.celery_app import app, send_via_celery
from backend.workers.outbox import (
    add_outbox_event,
    claim_for_consumption,
    commit_and_kick,
    dispatch_pending,
    mark_consumer_failed,
    requeue_stale_dispatched,
)
from backend.workflows.executor import Outcome, advance
from backend.workflows.graph import Queue
from backend.workflows.service import recover_stalled_runs

log = get_logger(__name__)

OUTBOX_SWEEP_LOCK = "youagent.outbox.sweep"


class OutboxConsumerTask(Task):  # type: ignore[type-arg]
    """Base for tasks fed by the outbox: a final failure is recorded on the event row.

    `on_failure` runs only once retries are exhausted (or for non-retryable errors), so
    the event is never left looking "dispatched" after its consumer has given up.
    """

    def on_failure(
        self,
        exc: Exception,
        task_id: str,
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
        einfo: ExceptionInfo,
    ) -> None:
        raw_id = kwargs.get("outbox_event_id")
        log.error("outbox_consumer_failed", task=self.name, error=type(exc).__name__)
        if not isinstance(raw_id, str):
            return
        try:
            event_id = uuid.UUID(raw_id)
            with runtime.session_factory()() as session, session.begin():
                mark_consumer_failed(session, event_id, f"consumer failed: {type(exc).__name__}")
        except (ValueError, SQLAlchemyError) as mark_exc:
            # The stale-dispatch sweep will still pick the event up later.
            log.exception("outbox_mark_failed_error", error=type(mark_exc).__name__)


@app.task(name="youagent.outbox.sweep", ignore_result=True)
def sweep_outbox() -> int:
    """Dispatch due outbox events. An advisory lock keeps concurrent sweeps from overlapping."""
    settings = get_settings()
    with runtime.session_factory()() as session, session.begin():
        if not try_advisory_xact_lock(session, OUTBOX_SWEEP_LOCK):
            return 0
        requeue_stale_dispatched(
            session, stale_after=timedelta(seconds=settings.outbox_redispatch_after_s)
        )
        result = dispatch_pending(
            session, send_via_celery, max_attempts=settings.outbox_max_attempts
        )
    if result.dispatched or result.failed or result.retried:
        log.info(
            "outbox_sweep",
            dispatched=result.dispatched,
            retried=result.retried,
            failed=result.failed,
        )
    return result.dispatched


@app.task(
    name="youagent.maintenance.ping",
    base=OutboxConsumerTask,
    ignore_result=True,
    autoretry_for=(OperationalError,),
    retry_backoff=True,
    retry_backoff_max=60,
    retry_jitter=True,
    max_retries=5,
)
def maintenance_ping(
    *, outbox_event_id: str, correlation_id: str | None = None, note: str | None = None
) -> bool:
    """Diagnostic round-trip through outbox -> broker -> worker -> database."""
    with bound_correlation_id(correlation_id) as cid:
        with runtime.session_factory()() as session, session.begin():
            if not claim_for_consumption(session, uuid.UUID(outbox_event_id)):
                log.info("maintenance_ping_duplicate", outbox_event_id=outbox_event_id)
                return False
            session.add(
                AuditEvent(
                    actor_type=ActorType.SYSTEM.value,
                    action="maintenance.ping",
                    summary=(note or "")[:200] or None,
                    correlation_id=cid,
                )
            )
        log.info("maintenance_ping_processed", outbox_event_id=outbox_event_id)
        return True


# ------------------------------------------------------------------ creative workflow
WORKFLOW_RECOVER_LOCK = "youagent.workflow.recover"
# Re-deliveries while another worker holds the run: retry for up to ~10 minutes; after
# that the recovery sweep takes over.
_LOCKED_MAX_RETRIES = 120
_QUEUE_TOPICS = {Queue.DEFAULT: "workflow.advance", Queue.MEDIA: "workflow.advance_media"}


def _advance(
    task: Task,  # type: ignore[type-arg]
    queue: Queue,
    *,
    outbox_event_id: str,
    correlation_id: str | None,
    run_id: str,
    decision: str | None,
) -> str:
    with (
        bound_correlation_id(correlation_id),
        structlog.contextvars.bound_contextvars(run_id=run_id),
    ):
        result = advance(
            runtime.workflow_context(),
            runtime.engine(),
            runtime.checkpointer(),
            uuid.UUID(run_id),
            queue=queue,
            decision=decision,
            outbox_event_id=uuid.UUID(outbox_event_id),
        )
        if result.outcome == Outcome.LOCKED:
            log.info("run_locked_retrying", queue=queue.value)
            raise task.retry(
                countdown=get_settings().workflow_lock_retry_s, max_retries=_LOCKED_MAX_RETRIES
            )
        if result.outcome == Outcome.HANDOVER and result.next_queue is not None:
            topic = _QUEUE_TOPICS[result.next_queue]
            factory = runtime.session_factory()
            session = factory()
            try:
                add_outbox_event(session, topic, {"run_id": run_id})
                commit_and_kick(
                    session,
                    factory,
                    send_via_celery,
                    max_attempts=get_settings().outbox_max_attempts,
                )
            finally:
                session.close()
        log.info("run_advanced", queue=queue.value, outcome=result.outcome.value)
        return result.outcome.value


_ADVANCE_OPTIONS: dict[str, Any] = {
    "base": OutboxConsumerTask,
    "bind": True,
    "ignore_result": True,
    "autoretry_for": (OperationalError,),
    "retry_backoff": True,
    "retry_backoff_max": 120,
    "retry_jitter": True,
    "max_retries": 8,
}


@app.task(name="youagent.workflow.advance", **_ADVANCE_OPTIONS)
def workflow_advance(
    self: Task,  # type: ignore[type-arg]
    *,
    outbox_event_id: str,
    run_id: str,
    correlation_id: str | None = None,
    decision: str | None = None,
) -> str:
    """Advance a run through its `default`-queue nodes (research → spend gate)."""
    return _advance(
        self,
        Queue.DEFAULT,
        outbox_event_id=outbox_event_id,
        correlation_id=correlation_id,
        run_id=run_id,
        decision=decision,
    )


@app.task(name="youagent.workflow.advance_media", **_ADVANCE_OPTIONS)
def workflow_advance_media(
    self: Task,  # type: ignore[type-arg]
    *,
    outbox_event_id: str,
    run_id: str,
    correlation_id: str | None = None,
) -> str:
    """Advance a run through its `media`-queue nodes (narration → visuals)."""
    return _advance(
        self,
        Queue.MEDIA,
        outbox_event_id=outbox_event_id,
        correlation_id=correlation_id,
        run_id=run_id,
        decision=None,
    )


@app.task(name="youagent.workflow.recover", ignore_result=True)
def workflow_recover() -> int:
    """Re-start runs whose worker died mid-step (beat-scheduled, single runner)."""
    settings = get_settings()
    factory = runtime.session_factory()
    session = factory()
    try:
        if not try_advisory_xact_lock(session, WORKFLOW_RECOVER_LOCK):
            session.rollback()
            return 0
        recovered = recover_stalled_runs(
            session, stall_after=timedelta(seconds=settings.workflow_stall_after_s)
        )
        commit_and_kick(
            session, factory, send_via_celery, max_attempts=settings.outbox_max_attempts
        )
    finally:
        session.close()
    return recovered
