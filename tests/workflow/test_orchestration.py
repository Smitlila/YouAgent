"""Brief creation, channel rules, step failures and the stalled-run recovery sweep."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session, sessionmaker

from backend.agents.orchestrator import create_brief, ensure_demo_channel
from backend.core.clock import utcnow
from backend.core.errors import ConflictError, ForbiddenError, ValidationFailedError
from backend.db.locks import try_advisory_xact_lock
from backend.db.models import (
    AuditEvent,
    Brief,
    OutboxEvent,
    StepAttempt,
    Topic,
    WorkflowRun,
)
from backend.domain.brief import ProductionBrief
from backend.domain.enums import OutboxStatus, RunStatus, RunStopReason, StepStatus
from backend.providers.mock import llm as mock_llm
from backend.workflows.context import WorkflowContext
from backend.workflows.events import list_run_events
from backend.workflows.executor import run_lock_name
from backend.workflows.service import recover_stalled_runs
from tests.integration.conftest import Owner
from tests.workflow.conftest import Channels, Runner


def _brief(channel_id: uuid.UUID, **overrides: Any) -> ProductionBrief:
    fields: dict[str, Any] = {"prompt": "Two science Shorts", "count": 2, **overrides}
    return ProductionBrief(channel_id=channel_id, **fields)


# -------------------------------------------------------------------- create_brief
def test_brief_creates_runs_events_outbox_and_audit_atomically(
    channels: Channels, db: Session, owner: Owner
) -> None:
    run_ids = channels.brief(channels.create(), count=3)
    runs = db.scalars(
        select(WorkflowRun).where(WorkflowRun.id.in_(run_ids)).order_by(WorkflowRun.sequence)
    ).all()
    assert [(r.sequence, r.status) for r in runs] == [(1, "queued"), (2, "queued"), (3, "queued")]
    for run_id in run_ids:
        assert [e.type for e in list_run_events(db, run_id)] == ["run.created"]
    starts = db.scalars(select(OutboxEvent).where(OutboxEvent.topic == "workflow.advance")).all()
    assert sorted(e.payload["run_id"] for e in starts) == sorted(str(r) for r in run_ids)
    assert (
        db.scalar(
            select(func.count()).select_from(AuditEvent).where(AuditEvent.action == "brief.created")
        )
        == 1
    )


def test_brief_creation_is_idempotent_per_key(
    channels: Channels, db: Session, owner: Owner
) -> None:
    channel = channels.create()
    first = create_brief(db, owner_id=owner.id, brief=_brief(channel.id), idempotency_key="k1")
    db.commit()
    again = create_brief(db, owner_id=owner.id, brief=_brief(channel.id), idempotency_key="k1")
    assert (first.created, again.created) == (True, False)
    assert [r.id for r in again.runs] == [r.id for r in first.runs]
    assert db.scalar(select(func.count()).select_from(Brief)) == 1
    with pytest.raises(ConflictError):
        create_brief(db, owner_id=owner.id, brief=_brief(channel.id, count=3), idempotency_key="k1")


def test_prohibited_topics_in_the_request_are_refused(
    channels: Channels, db: Session, owner: Owner
) -> None:
    channel = channels.create(prohibited=["gambling", "Crypto"])
    with pytest.raises(ValidationFailedError) as raised:
        create_brief(
            db,
            owner_id=owner.id,
            brief=ProductionBrief(channel_id=channel.id, prompt="A short on crypto tips"),
        )
    assert raised.value.details == {"prohibited": ["Crypto"]}
    # Whole words only: "cryptography" is not "crypto".
    create_brief(
        db,
        owner_id=owner.id,
        brief=ProductionBrief(channel_id=channel.id, prompt="Cryptography basics"),
    )


def test_someone_elses_channel_is_refused(channels: Channels, db: Session) -> None:
    # One owner today (uq_users_single_owner); the ownership check still guards every call.
    channel = channels.create()
    with pytest.raises(ForbiddenError):
        create_brief(db, owner_id=uuid.uuid4(), brief=_brief(channel.id))


def test_demo_channel_is_created_once(db: Session, owner: Owner) -> None:
    first = ensure_demo_channel(db, owner.id, now=utcnow())
    second = ensure_demo_channel(db, owner.id, now=utcnow())
    assert first.id == second.id
    assert first.name == "Demo channel"


# ----------------------------------------------------------- rules inside the run
def test_model_proposed_topics_respect_prohibited_topics(
    ctx: WorkflowContext, runner: Runner, channels: Channels, db: Session
) -> None:
    channel = channels.create(prohibited=["glass jellies", "ice towers"])
    run_id = channels.brief(channel, prompt="An original science Short")[0]
    runner.run_inline(ctx, run_id)
    title = db.scalars(select(Topic.title).where(Topic.run_id == run_id)).one().lower()
    assert "glass jellies" not in title
    assert "ice towers" not in title


def test_no_allowed_topic_fails_the_run_clearly(
    ctx: WorkflowContext, runner: Runner, channels: Channels, db: Session
) -> None:
    run_id = channels.brief(
        channels.create(prohibited=["Tessaly"]), prompt="An original science Short"
    )[0]
    runner.run_inline(ctx, run_id)
    db.expire_all()
    run = db.get_one(WorkflowRun, run_id)
    assert (run.status, run.error_code) == (
        RunStatus.FAILED.value,
        RunStopReason.VALIDATION_ERROR.value,
    )
    assert "prohibited" in (run.error_message or "")


def test_invalid_llm_output_fails_the_step_after_two_repairs(
    ctx: WorkflowContext,
    runner: Runner,
    channels: Channels,
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, Any]] = []

    def broken_script(context: dict[str, Any]) -> dict[str, Any]:
        calls.append(context)
        return {"hook": "", "unexpected": True}

    monkeypatch.setitem(mock_llm._TASKS, "script.write", broken_script)
    run_id = channels.brief(channels.create())[0]
    runner.run_inline(ctx, run_id)

    db.expire_all()
    run = db.get_one(WorkflowRun, run_id)
    assert (run.status, run.error_code) == (
        RunStatus.FAILED.value,
        RunStopReason.LLM_OUTPUT_INVALID.value,
    )
    assert "invalid output for 'script.write' 3 times" in (run.error_message or "")
    assert len(calls) == 3  # the first call plus two repairs
    script_attempts = db.scalars(
        select(StepAttempt).where(StepAttempt.run_id == run_id, StepAttempt.step == "script")
    ).all()
    assert [(a.status, a.error_kind) for a in script_attempts] == [
        (StepStatus.FAILED.value, RunStopReason.LLM_OUTPUT_INVALID.value)
    ]
    events = [e.type for e in list_run_events(db, run_id, limit=500)]
    assert "step.failed" in events
    assert run.current_script_id is None  # nothing invalid was persisted


# ----------------------------------------------------------------- recovery sweep
def _stall(db: Session, run_id: uuid.UUID, status: RunStatus = RunStatus.GENERATING) -> None:
    db.execute(
        update(WorkflowRun)
        .where(WorkflowRun.id == run_id)
        .values(status=status.value, updated_at=utcnow() - timedelta(minutes=5))
    )
    db.execute(
        update(OutboxEvent).values(status=OutboxStatus.DISPATCHED.value, consumed_at=utcnow())
    )
    db.commit()


def _starts(db: Session, run_id: uuid.UUID) -> int:
    return db.scalar(select(func.count()).select_from(OutboxEvent).where(
        OutboxEvent.topic == "workflow.advance",
        OutboxEvent.payload["run_id"].astext == str(run_id))) or 0  # fmt: skip


def test_recovery_restarts_a_stalled_run_once(channels: Channels, db: Session) -> None:
    run_id = channels.brief(channels.create())[0]
    _stall(db, run_id)
    assert recover_stalled_runs(db, stall_after=timedelta(seconds=60)) == 1
    db.commit()
    assert _starts(db, run_id) == 2
    # The new start event is still undelivered, so a second sweep does nothing.
    assert recover_stalled_runs(db, stall_after=timedelta(seconds=60)) == 0


def test_recovery_leaves_alone_runs_that_are_fresh_owned_or_not_processing(
    channels: Channels, db: Session, session_factory: sessionmaker[Session]
) -> None:
    fresh, owned, waiting = channels.brief(channels.create(), count=3)
    for run_id in (owned, waiting):
        _stall(db, run_id)
    _stall(db, waiting, RunStatus.AWAITING_SPEND_APPROVAL)
    db.execute(
        update(WorkflowRun)
        .where(WorkflowRun.id == fresh)
        .values(status=RunStatus.RESEARCHING.value)
    )
    db.commit()
    with session_factory() as live_worker:
        assert try_advisory_xact_lock(live_worker, run_lock_name(owned))
        assert recover_stalled_runs(db, stall_after=timedelta(seconds=60)) == 0
        live_worker.rollback()
    db.rollback()
    assert recover_stalled_runs(db, stall_after=timedelta(seconds=60)) == 1  # `owned`, now
    db.commit()
    assert (_starts(db, fresh), _starts(db, owned), _starts(db, waiting)) == (1, 2, 1)
