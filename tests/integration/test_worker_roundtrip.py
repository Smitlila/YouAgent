"""Outbox -> Redis broker -> real Celery worker -> PostgreSQL, end to end."""

from __future__ import annotations

import time
from collections.abc import Iterator

import pytest
from celery.contrib.testing.worker import start_worker
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from backend.core.correlation import bound_correlation_id
from backend.db.models import AuditEvent, OutboxEvent
from backend.workers.celery_app import app, send_via_celery
from backend.workers.outbox import add_outbox_event, commit_and_kick


@pytest.fixture
def worker(engine: object) -> Iterator[None]:
    with start_worker(app, pool="solo", perform_ping_check=False, shutdown_timeout=20):
        yield


def _wait_for(predicate: object, timeout_s: float = 20.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():  # type: ignore[operator]
            return True
        time.sleep(0.1)
    return False


def test_outbox_event_is_processed_by_a_real_worker(
    worker: None, db: Session, session_factory: sessionmaker[Session]
) -> None:
    with bound_correlation_id("roundtrip-corr-1"):
        event = add_outbox_event(db, "maintenance.ping", {"note": "round trip"})
    commit_and_kick(db, session_factory, send_via_celery)

    def processed() -> bool:
        db.expire_all()
        return db.get_one(OutboxEvent, event.id).consumed_at is not None

    assert _wait_for(processed), "worker did not process the event"
    audit = db.scalars(select(AuditEvent).where(AuditEvent.action == "maintenance.ping")).one()
    assert audit.correlation_id == "roundtrip-corr-1"
    assert audit.summary == "round trip"

    # A duplicate delivery (e.g. broker redelivery) is ignored by the consumer.
    send_via_celery(
        "youagent.maintenance.ping",
        kwargs={"outbox_event_id": str(event.id), "correlation_id": None, "note": "dup"},
        queue="default",
        task_id=f"{event.id}-dup",
    )
    time.sleep(1.5)
    count = len(db.scalars(select(AuditEvent).where(AuditEvent.action == "maintenance.ping")).all())
    assert count == 1
