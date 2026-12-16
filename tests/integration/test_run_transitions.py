"""Guarded transitions in the database: the state machine is enforced server-side."""

from __future__ import annotations

import threading
import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from backend.core.errors import ConflictError, InvalidTransitionError
from backend.db.models import Brief, Channel, RunEvent, WorkflowRun
from backend.domain.enums import RunStatus
from backend.workflows.runs import ensure_status, transition_run
from tests.integration.conftest import Owner


def make_run(db: Session, owner: Owner) -> uuid.UUID:
    channel = Channel(owner_id=owner.id, name="c")
    db.add(channel)
    db.flush()
    brief = Brief(
        channel_id=channel.id,
        created_by_id=owner.id,
        prompt="p",
        language="en",
        target_seconds=45,
        count=1,
    )
    db.add(brief)
    db.flush()
    run = WorkflowRun(brief_id=brief.id, channel_id=channel.id, sequence=1)
    db.add(run)
    db.commit()
    return run.id


def test_allowed_transition_updates_status_timestamps_and_emits_an_event(
    db: Session, owner: Owner
) -> None:
    run_id = make_run(db, owner)
    transition_run(db, run_id, RunStatus.RESEARCHING)
    db.commit()
    run = db.get_one(WorkflowRun, run_id)
    assert run.status == "researching"
    assert run.started_at is not None
    event = db.scalars(select(RunEvent).where(RunEvent.run_id == run_id)).one()
    assert event.type == "run.status_changed"
    assert event.data == {"from": "queued", "to": "researching"}


def test_disallowed_transition_is_rejected_and_nothing_changes(db: Session, owner: Owner) -> None:
    run_id = make_run(db, owner)
    with pytest.raises(InvalidTransitionError):
        transition_run(db, run_id, RunStatus.PUBLISHED)
    db.rollback()
    assert db.get_one(WorkflowRun, run_id).status == "queued"


def test_stop_reason_is_recorded_and_cleared_on_resume(db: Session, owner: Owner) -> None:
    run_id = make_run(db, owner)
    transition_run(db, run_id, RunStatus.RESEARCHING)
    transition_run(
        db, run_id, RunStatus.BLOCKED, error_code="budget_exceeded", error_message="no headroom"
    )
    db.commit()
    run = db.get_one(WorkflowRun, run_id)
    assert (run.error_code, run.finished_at is not None) == ("budget_exceeded", True)
    transition_run(db, run_id, RunStatus.RESEARCHING)
    db.commit()
    run = db.get_one(WorkflowRun, run_id)
    assert (run.error_code, run.error_message, run.finished_at) == (None, None, None)


def test_expected_status_mismatch_is_a_conflict(db: Session, owner: Owner) -> None:
    run_id = make_run(db, owner)
    with pytest.raises(ConflictError):
        transition_run(db, run_id, RunStatus.RESEARCHING, expected=RunStatus.SCRIPTING)


def test_ensure_status_is_idempotent(db: Session, owner: Owner) -> None:
    run_id = make_run(db, owner)
    ensure_status(db, run_id, RunStatus.RESEARCHING)
    ensure_status(db, run_id, RunStatus.RESEARCHING)
    db.commit()
    assert len(db.scalars(select(RunEvent).where(RunEvent.run_id == run_id)).all()) == 1


def test_concurrent_writers_cannot_both_move_a_run(
    db: Session, owner: Owner, session_factory: sessionmaker[Session]
) -> None:
    run_id = make_run(db, owner)
    barrier = threading.Barrier(2)
    outcomes: list[str] = []

    def worker(target: RunStatus) -> None:
        with session_factory() as session:
            session.get_one(WorkflowRun, run_id)  # read the queued state first
            barrier.wait()
            try:
                transition_run(session, run_id, target)
                session.commit()
                outcomes.append("moved")
            except (ConflictError, InvalidTransitionError):
                session.rollback()
                outcomes.append("rejected")

    threads = [
        threading.Thread(target=worker, args=(t,))
        for t in (RunStatus.RESEARCHING, RunStatus.CANCELED)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert sorted(outcomes) == ["moved", "rejected"]
