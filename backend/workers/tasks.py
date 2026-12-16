"""Celery tasks. Every task is idempotent and binds the caller's correlation ID."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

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
    claim_for_consumption,
    dispatch_pending,
    mark_consumer_failed,
    requeue_stale_dispatched,
)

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
