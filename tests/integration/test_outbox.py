from __future__ import annotations

import threading
import time
import uuid
from collections import Counter
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from backend.core.clock import utcnow
from backend.core.correlation import bound_correlation_id
from backend.db.locks import try_advisory_xact_lock
from backend.db.models import AuditEvent, OutboxEvent
from backend.workers import tasks
from backend.workers.outbox import (
    add_outbox_event,
    claim_for_consumption,
    commit_and_kick,
    dispatch_pending,
    requeue_stale_dispatched,
)


class RecordingSender:
    def __init__(self, delay_s: float = 0.0, fail: bool = False) -> None:
        self.calls: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        self._delay_s = delay_s
        self._fail = fail

    def __call__(self, task_name: str, *, kwargs: dict[str, Any], queue: str, task_id: str) -> None:
        if self._delay_s:
            time.sleep(self._delay_s)
        if self._fail:
            raise ConnectionError("broker down")
        with self._lock:
            self.calls.append({"task": task_name, "kwargs": kwargs, "queue": queue, "id": task_id})


def _event(db: Session, event_id: uuid.UUID) -> OutboxEvent:
    db.expire_all()
    return db.get_one(OutboxEvent, event_id)


def test_rolled_back_transaction_enqueues_nothing(db: Session) -> None:
    add_outbox_event(db, "maintenance.ping", {"note": "never"})
    db.rollback()
    assert db.scalar(select(func.count()).select_from(OutboxEvent)) == 0


def test_commit_and_kick_dispatches_once_with_correlation(
    db: Session, session_factory: sessionmaker[Session]
) -> None:
    sender = RecordingSender()
    with bound_correlation_id("req-correlation-1"):
        event = add_outbox_event(db, "maintenance.ping", {"note": "hello"})
    commit_and_kick(db, session_factory, sender)

    assert len(sender.calls) == 1
    call = sender.calls[0]
    assert call["task"] == "youagent.maintenance.ping"
    assert call["queue"] == "default"
    assert call["id"] == str(event.id)
    assert call["kwargs"] == {
        "note": "hello",
        "outbox_event_id": str(event.id),
        "correlation_id": "req-correlation-1",
    }
    stored = _event(db, event.id)
    assert stored.status == "dispatched"
    assert stored.attempts == 1
    assert stored.dispatched_at is not None
    # The periodic sweep finds nothing left to do.
    with session_factory.begin() as sweep:
        assert dispatch_pending(sweep, sender).dispatched == 0
    assert len(sender.calls) == 1


def test_kick_failure_is_left_for_the_sweep(
    db: Session, session_factory: sessionmaker[Session]
) -> None:
    def broken_factory() -> Session:
        raise ConnectionError("database briefly unavailable")

    event = add_outbox_event(db, "maintenance.ping", {})
    commit_and_kick(db, broken_factory, RecordingSender())  # type: ignore[arg-type]
    assert _event(db, event.id).status == "pending"  # committed, not lost
    sender = RecordingSender()
    with session_factory.begin() as sweep:
        assert dispatch_pending(sweep, sender).dispatched == 1


def test_concurrent_sweepers_and_kick_send_each_event_exactly_once(
    db: Session, session_factory: sessionmaker[Session]
) -> None:
    ids = [add_outbox_event(db, "maintenance.ping", {"note": str(i)}).id for i in range(30)]
    db.commit()
    sender = RecordingSender(delay_s=0.01)  # hold row locks while "sending"
    barrier = threading.Barrier(4)
    errors: list[BaseException] = []

    def sweep(only_ids: list[uuid.UUID] | None) -> None:
        try:
            barrier.wait()
            with session_factory.begin() as session:
                dispatch_pending(session, sender, ids=only_ids, limit=50)
        except BaseException as exc:  # surfaced below
            errors.append(exc)

    workers = [
        threading.Thread(target=sweep, args=(None,)),
        threading.Thread(target=sweep, args=(None,)),
        threading.Thread(target=sweep, args=(None,)),
        threading.Thread(target=sweep, args=(ids[:10],)),  # a post-commit kick racing the sweeps
    ]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(30)
    assert not errors
    sent = Counter(call["id"] for call in sender.calls)
    assert sent == Counter({str(i): 1 for i in ids})
    assert db.scalar(select(func.count()).where(OutboxEvent.status == "dispatched")) == 30


def test_send_failures_back_off_then_fail_terminally(
    db: Session, session_factory: sessionmaker[Session]
) -> None:
    event = add_outbox_event(db, "maintenance.ping", {})
    db.commit()
    failing = RecordingSender(fail=True)

    with session_factory.begin() as session:
        result = dispatch_pending(session, failing, max_attempts=2)
    assert (result.dispatched, result.retried, result.failed) == (0, 1, 0)
    stored = _event(db, event.id)
    assert stored.status == "pending"
    assert stored.attempts == 1
    assert stored.last_error == "ConnectionError: broker down"
    assert stored.available_at > utcnow()

    with session_factory.begin() as session:  # not due yet
        assert dispatch_pending(session, failing, max_attempts=2).retried == 0

    db.execute(update(OutboxEvent).values(available_at=utcnow()))
    db.commit()
    with session_factory.begin() as session:
        result = dispatch_pending(session, failing, max_attempts=2)
    assert result.failed == 1
    assert _event(db, event.id).status == "failed"


def test_unknown_topic_rows_fail_without_sending(
    db: Session, session_factory: sessionmaker[Session]
) -> None:
    rogue = OutboxEvent(topic="legacy.removed", payload={})
    db.add(rogue)
    db.commit()
    sender = RecordingSender()
    with session_factory.begin() as session:
        assert dispatch_pending(session, sender).failed == 1
    assert sender.calls == []
    assert _event(db, rogue.id).last_error == "unknown topic"


def test_empty_id_list_is_a_no_op(session_factory: sessionmaker[Session]) -> None:
    with session_factory.begin() as session:
        assert dispatch_pending(session, RecordingSender(), ids=[]).dispatched == 0


def test_consumption_claim_is_idempotent_and_rolls_back(
    db: Session, session_factory: sessionmaker[Session]
) -> None:
    event = add_outbox_event(db, "maintenance.ping", {})
    db.commit()

    with session_factory() as session:  # a failed consumer attempt
        assert claim_for_consumption(session, event.id) is True
        session.rollback()
    assert _event(db, event.id).consumed_at is None

    with session_factory.begin() as session:
        assert claim_for_consumption(session, event.id) is True
    with session_factory.begin() as session:
        assert claim_for_consumption(session, event.id) is False


def test_maintenance_ping_task_is_idempotent(db: Session) -> None:
    event = add_outbox_event(db, "maintenance.ping", {})
    db.commit()
    kwargs = {"outbox_event_id": str(event.id), "correlation_id": "task-corr-1", "note": "x"}
    assert tasks.maintenance_ping.run(**kwargs) is True
    assert tasks.maintenance_ping.run(**kwargs) is False
    audits = db.scalars(select(AuditEvent).where(AuditEvent.action == "maintenance.ping")).all()
    assert len(audits) == 1
    assert audits[0].correlation_id == "task-corr-1"


def test_sweep_task_skips_when_another_sweep_holds_the_lock(
    db: Session, session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    add_outbox_event(db, "maintenance.ping", {})
    db.commit()
    sender = RecordingSender()
    monkeypatch.setattr(tasks, "send_via_celery", sender)

    with session_factory.begin() as holder:
        assert try_advisory_xact_lock(holder, tasks.OUTBOX_SWEEP_LOCK)
        assert tasks.sweep_outbox.run() == 0
    assert sender.calls == []
    assert tasks.sweep_outbox.run() == 1
    assert len(sender.calls) == 1


def test_stale_dispatched_events_are_requeued_and_capped(
    db: Session, session_factory: sessionmaker[Session]
) -> None:
    stale = add_outbox_event(db, "maintenance.ping", {"note": "lost message"})
    fresh = add_outbox_event(db, "maintenance.ping", {"note": "in flight"})
    done = add_outbox_event(db, "maintenance.ping", {"note": "consumed"})
    db.commit()
    with session_factory.begin() as session:
        dispatch_pending(session, RecordingSender())
    long_ago = utcnow() - timedelta(hours=5)
    db.execute(
        update(OutboxEvent)
        .where(OutboxEvent.id.in_([stale.id, done.id]))
        .values(dispatched_at=long_ago)
    )
    db.execute(update(OutboxEvent).where(OutboxEvent.id == done.id).values(consumed_at=utcnow()))
    db.commit()

    with session_factory.begin() as session:
        assert requeue_stale_dispatched(session, stale_after=timedelta(hours=4)) == 1
    assert _event(db, stale.id).status == "pending"
    assert _event(db, fresh.id).status == "dispatched"
    assert _event(db, done.id).status == "dispatched"

    sender = RecordingSender()
    with session_factory.begin() as session:
        assert dispatch_pending(session, sender, max_attempts=2).dispatched == 1
    assert _event(db, stale.id).attempts == 2
    # Lost again: the attempt cap turns the next re-queue into a terminal failure.
    db.execute(update(OutboxEvent).where(OutboxEvent.id == stale.id).values(dispatched_at=long_ago))
    db.commit()
    with session_factory.begin() as session:
        requeue_stale_dispatched(session, stale_after=timedelta(hours=4))
        assert dispatch_pending(session, sender, max_attempts=2).failed == 1
    exhausted = _event(db, stale.id)
    assert (exhausted.status, exhausted.last_error) == ("failed", "attempt limit reached")
    assert len(sender.calls) == 1  # never sent a third time


def test_final_consumer_failure_marks_the_event_failed(db: Session) -> None:
    event = add_outbox_event(db, "maintenance.ping", {})
    consumed = add_outbox_event(db, "maintenance.ping", {})
    db.execute(update(OutboxEvent).values(status="dispatched"))
    db.commit()
    db.execute(
        update(OutboxEvent).where(OutboxEvent.id == consumed.id).values(consumed_at=utcnow())
    )
    db.commit()

    for target in (event, consumed):
        tasks.maintenance_ping.on_failure(
            OperationalError("SELECT 1", {}, Exception("db down")),
            "task-id",
            (),
            {"outbox_event_id": str(target.id)},
            None,  # type: ignore[arg-type]
        )
    failed = _event(db, event.id)
    assert failed.status == "failed"
    assert failed.last_error == "consumer failed: OperationalError"
    assert _event(db, consumed.id).status == "dispatched"  # consumed events are left alone

    # Malformed kwargs never raise from the failure hook.
    tasks.maintenance_ping.on_failure(ValueError("x"), "t", (), {}, None)  # type: ignore[arg-type]
    tasks.maintenance_ping.on_failure(
        ValueError("x"),
        "t",
        (),
        {"outbox_event_id": "not-a-uuid"},
        None,  # type: ignore[arg-type]
    )


def test_requeued_event_consumed_meanwhile_is_not_resent(
    db: Session, session_factory: sessionmaker[Session]
) -> None:
    event = add_outbox_event(db, "maintenance.ping", {})
    db.commit()
    # Re-queued as stale, then the slow original consumer committed its claim.
    db.execute(
        update(OutboxEvent)
        .where(OutboxEvent.id == event.id)
        .values(status="pending", attempts=1, consumed_at=utcnow())
    )
    db.commit()
    sender = RecordingSender()
    with session_factory.begin() as session:
        dispatch_pending(session, sender)
    assert sender.calls == []
    stored = _event(db, event.id)
    assert (stored.status, stored.attempts) == ("dispatched", 1)
