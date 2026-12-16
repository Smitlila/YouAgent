"""Transactional outbox (D-006).

Producers call `add_outbox_event` inside the same transaction as their state
change. After commit, `dispatch_pending(ids=...)` gives a best-effort low-latency
kick; the beat-scheduled sweep picks up anything left behind. Claiming uses
`FOR UPDATE SKIP LOCKED`, so concurrent dispatchers never send the same event
twice. Consumers call `claim_for_consumption` in their own transaction, which
makes processing idempotent even if a message is delivered more than once.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Protocol

from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from backend.core.clock import utcnow
from backend.core.correlation import get_correlation_id
from backend.core.errors import ValidationFailedError
from backend.core.logging import get_logger
from backend.core.metrics import OUTBOX_DISPATCH_FAILURES, OUTBOX_DISPATCHED
from backend.db.models import OutboxEvent
from backend.domain.enums import OutboxStatus

log = get_logger(__name__)

_SESSION_KEY = "youagent.outbox_event_ids"
_MAX_BACKOFF_S = 300


@dataclass(frozen=True, slots=True)
class Route:
    task_name: str
    queue: str
    payload_keys: frozenset[str] = frozenset()


# Topic -> Celery task. Unknown topics and unexpected payload keys are rejected at
# write time, so a malformed event can never reach (and fail inside) a consumer.
TOPIC_ROUTES: Mapping[str, Route] = {
    "maintenance.ping": Route("youagent.maintenance.ping", "default", frozenset({"note"})),
    # Advance a creative run on the queue its next graph node belongs to (D-008).
    "workflow.advance": Route(
        "youagent.workflow.advance", "default", frozenset({"run_id", "decision"})
    ),
    "workflow.advance_media": Route(
        "youagent.workflow.advance_media", "media", frozenset({"run_id"})
    ),
}
WORKFLOW_TOPICS = ("workflow.advance", "workflow.advance_media")
RESERVED_KEYS = frozenset({"outbox_event_id", "correlation_id"})


class TaskSender(Protocol):
    def __call__(
        self, task_name: str, *, kwargs: dict[str, Any], queue: str, task_id: str
    ) -> None: ...


@dataclass(frozen=True, slots=True)
class DispatchResult:
    dispatched: int
    retried: int
    failed: int


def add_outbox_event(session: Session, topic: str, payload: Mapping[str, Any]) -> OutboxEvent:
    """Stage an event in the caller's transaction (no commit here)."""
    route = TOPIC_ROUTES.get(topic)
    if route is None:
        raise ValidationFailedError(f"Unknown outbox topic: {topic!r}")
    unexpected = set(payload) - route.payload_keys
    if unexpected:
        raise ValidationFailedError(f"Unexpected payload keys for {topic!r}: {sorted(unexpected)}")
    event = OutboxEvent(topic=topic, payload=dict(payload), correlation_id=get_correlation_id())
    session.add(event)
    session.flush()
    session.info.setdefault(_SESSION_KEY, []).append(event.id)
    return event


def take_staged_event_ids(session: Session) -> list[uuid.UUID]:
    ids: list[uuid.UUID] = session.info.pop(_SESSION_KEY, [])
    return ids


def _backoff(attempts: int) -> timedelta:
    return timedelta(seconds=min(_MAX_BACKOFF_S, 2 ** min(attempts, 16)))


def dispatch_pending(
    session: Session,
    send: TaskSender,
    *,
    ids: list[uuid.UUID] | None = None,
    limit: int = 100,
    max_attempts: int = 10,
) -> DispatchResult:
    """Claim due pending events and hand them to the queue. Caller owns the transaction."""
    now = utcnow()
    query = (
        select(OutboxEvent)
        .where(OutboxEvent.status == OutboxStatus.PENDING.value, OutboxEvent.available_at <= now)
        .order_by(OutboxEvent.available_at, OutboxEvent.id)
        .limit(limit)
        .with_for_update(skip_locked=True)
    )
    if ids is not None:
        if not ids:
            return DispatchResult(0, 0, 0)
        query = query.where(OutboxEvent.id.in_(ids))

    dispatched = retried = failed = 0
    for event in session.scalars(query):
        route = TOPIC_ROUTES.get(event.topic)
        if event.consumed_at is not None:
            # Re-queued as stale, then the original (slow) consumer finished: nothing to send.
            event.status = OutboxStatus.DISPATCHED.value
            continue
        if event.attempts >= max_attempts:
            # Reached through stale re-queues: the message keeps getting lost or abandoned.
            event.status = OutboxStatus.FAILED.value
            event.last_error = "attempt limit reached"
            failed += 1
            OUTBOX_DISPATCH_FAILURES.labels(topic=event.topic, terminal="true").inc()
            log.error("outbox_attempts_exhausted", outbox_event_id=str(event.id))
            continue
        event.attempts += 1
        if route is None:
            event.status = OutboxStatus.FAILED.value
            event.last_error = "unknown topic"
            failed += 1
            OUTBOX_DISPATCH_FAILURES.labels(topic=event.topic, terminal="true").inc()
            log.error("outbox_unknown_topic", outbox_event_id=str(event.id), topic=event.topic)
            continue
        kwargs = {
            **event.payload,
            "outbox_event_id": str(event.id),
            "correlation_id": event.correlation_id,
        }
        try:
            send(route.task_name, kwargs=kwargs, queue=route.queue, task_id=str(event.id))
        except Exception as exc:  # noqa: BLE001 - any broker failure is retried later
            terminal = event.attempts >= max_attempts
            event.last_error = f"{type(exc).__name__}: {str(exc)[:200]}"
            if terminal:
                event.status = OutboxStatus.FAILED.value
                failed += 1
            else:
                event.available_at = now + _backoff(event.attempts)
                retried += 1
            OUTBOX_DISPATCH_FAILURES.labels(topic=event.topic, terminal=str(terminal).lower()).inc()
            log.warning(
                "outbox_dispatch_failed",
                outbox_event_id=str(event.id),
                topic=event.topic,
                attempts=event.attempts,
                terminal=terminal,
                error=type(exc).__name__,
            )
            continue
        event.status = OutboxStatus.DISPATCHED.value
        event.dispatched_at = now
        event.last_error = None
        dispatched += 1
        OUTBOX_DISPATCHED.labels(topic=event.topic).inc()
    return DispatchResult(dispatched=dispatched, retried=retried, failed=failed)


def requeue_stale_dispatched(session: Session, *, stale_after: timedelta) -> int:
    """Return long-unconsumed dispatched events to `pending` (lost or abandoned messages).

    The attempt cap in `dispatch_pending` still applies, so this can never loop forever.
    """
    cutoff = utcnow() - stale_after
    requeued = session.execute(
        update(OutboxEvent)
        .where(
            OutboxEvent.status == OutboxStatus.DISPATCHED.value,
            OutboxEvent.consumed_at.is_(None),
            OutboxEvent.dispatched_at < cutoff,
        )
        .values(status=OutboxStatus.PENDING.value, available_at=utcnow())
        .returning(OutboxEvent.id)
    ).all()
    if requeued:
        log.warning("outbox_requeued_stale", events=len(requeued))
    return len(requeued)


def mark_consumer_failed(session: Session, event_id: uuid.UUID, error: str) -> bool:
    """Record that a consumer gave up on an event (unless it was consumed meanwhile)."""
    failed = session.execute(
        update(OutboxEvent)
        .where(OutboxEvent.id == event_id, OutboxEvent.consumed_at.is_(None))
        .values(status=OutboxStatus.FAILED.value, last_error=error[:500])
        .returning(OutboxEvent.id)
    ).first()
    return failed is not None


def commit_and_kick(
    session: Session,
    session_factory: sessionmaker[Session],
    send: TaskSender,
    *,
    max_attempts: int = 10,
) -> None:
    """Commit the caller's transaction, then try to dispatch its staged events now.

    Kick failures are logged, never raised: the periodic sweep is the guarantee.
    """
    session.commit()
    ids = take_staged_event_ids(session)
    if not ids:
        return
    try:
        with session_factory() as kick_session, kick_session.begin():
            dispatch_pending(kick_session, send, ids=ids, max_attempts=max_attempts)
    except Exception as exc:  # noqa: BLE001 - sweep will retry; request must not fail
        log.warning("outbox_kick_failed", error=type(exc).__name__, events=len(ids))


def claim_for_consumption(session: Session, event_id: uuid.UUID) -> bool:
    """Mark an event consumed; False if another delivery already processed it.

    Run inside the consumer's work transaction so a failed attempt un-claims on rollback.
    """
    claimed = session.execute(
        update(OutboxEvent)
        .where(OutboxEvent.id == event_id, OutboxEvent.consumed_at.is_(None))
        .values(consumed_at=utcnow())
        .returning(OutboxEvent.id)
    ).first()
    return claimed is not None
