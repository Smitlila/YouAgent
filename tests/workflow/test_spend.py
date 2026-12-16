"""M2a acceptance: the spend gate, approvals, and budget stops inside a real run.

The mock image provider is given a *test-only* price so the budget logic has something
to count; mock output is still labelled mock and nothing real is ever spent.
"""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.core.errors import ConflictError
from backend.db.models import (
    Asset,
    AuditEvent,
    Brief,
    BudgetAccount,
    BudgetReservation,
    CostLedgerEntry,
    OutboxEvent,
    Scene,
    StepAttempt,
    WorkflowRun,
)
from backend.domain.enums import ReservationStatus, RunStatus, RunStopReason, StepStatus
from backend.providers.base import (
    ImageRequest,
    MediaResult,
    ProviderError,
    ProviderErrorKind,
    ProviderJob,
)
from backend.providers.mock.image import MockImage
from backend.workflows.context import WorkflowContext
from backend.workflows.events import list_run_events
from backend.workflows.executor import Outcome
from backend.workflows.runs import transition_run
from backend.workflows.service import decide_spend
from tests.integration.conftest import Owner
from tests.workflow.conftest import Channels, ContextFactory, Runner, load_config, priced

IMAGE_PRICE = 40_000  # $0.04 per image (test-only)
QUOTED_IMAGE = IMAGE_PRICE * 120 // 100  # + 20 % retry margin


def _run(db: Session, run_id: uuid.UUID) -> WorkflowRun:
    db.expire_all()
    return db.get_one(WorkflowRun, run_id)


def _scene_count(db: Session, run: WorkflowRun) -> int:
    return (
        db.scalar(
            select(func.count())
            .select_from(Scene)
            .where(Scene.storyboard_id == run.current_storyboard_id)
        )
        or 0
    )


@pytest.fixture
def priced_ctx(make_context: ContextFactory) -> WorkflowContext:
    return make_context(load_config(mock_image=priced(IMAGE_PRICE, "image")))


def test_estimate_above_threshold_waits_then_approval_resumes(
    priced_ctx: WorkflowContext,
    runner: Runner,
    channels: Channels,
    db: Session,
    owner: Owner,
) -> None:
    run_id = channels.brief(channels.create())[0]

    results = runner.run_inline(priced_ctx, run_id)
    assert [r.outcome for r in results] == [Outcome.WAITING]
    run = _run(db, run_id)
    assert run.status == RunStatus.AWAITING_SPEND_APPROVAL.value
    scenes = _scene_count(db, run)
    assert run.spend_estimate_micro_usd == scenes * QUOTED_IMAGE
    assert db.scalar(select(func.count()).select_from(Asset).where(Asset.run_id == run_id)) == 0
    events = [e.type for e in list_run_events(db, run_id, limit=500)]
    assert events.count("run.spend_approval_required") == 1

    # Delivering again while waiting is harmless.
    assert runner.advance(priced_ctx, run_id).outcome == Outcome.WAITING

    decide_spend(db, run_id, approver_id=owner.id, approve=True)
    db.commit()
    assert _run(db, run_id).status == RunStatus.GENERATING.value
    resume = db.scalars(
        select(OutboxEvent)
        .where(OutboxEvent.topic == "workflow.advance")
        .order_by(OutboxEvent.created_at.desc())
    ).first()
    assert resume is not None
    assert resume.payload["decision"] == "approved"

    results = runner.run_inline(priced_ctx, run_id)
    assert results[-1].outcome == Outcome.FINISHED
    run = _run(db, run_id)
    assert (run.status, run.error_code) == (
        RunStatus.BLOCKED.value,
        RunStopReason.STAGE_UNAVAILABLE.value,
    )
    # Every image was reserved, then committed at its real (un-margined) price.
    reservations = db.scalars(
        select(BudgetReservation).where(BudgetReservation.run_id == run_id)
    ).all()
    assert len(reservations) == scenes
    assert {r.status for r in reservations} == {ReservationStatus.COMMITTED.value}
    assert all(r.estimate_micro_usd == QUOTED_IMAGE for r in reservations)
    assert all(r.actual_micro_usd == IMAGE_PRICE for r in reservations)
    committed = db.scalar(
        select(func.sum(CostLedgerEntry.amount_micro_usd)).where(CostLedgerEntry.kind == "commit")
    )
    assert committed == scenes * IMAGE_PRICE
    images = db.scalars(select(Asset).where(Asset.run_id == run_id, Asset.kind == "image")).all()
    assert all(a.cost_micro_usd == IMAGE_PRICE for a in images)
    # The gate ran twice (pause, resume) but generation happened once.
    gate = db.scalars(
        select(StepAttempt).where(StepAttempt.run_id == run_id, StepAttempt.step == "spend_gate")
    ).all()
    assert all(a.status == StepStatus.SUCCEEDED.value for a in gate)
    audit = db.scalars(select(AuditEvent.action).where(AuditEvent.target_id == run_id)).all()
    assert "run.spend_approved" in audit


def test_rejecting_the_estimate_cancels_the_run(
    priced_ctx: WorkflowContext,
    runner: Runner,
    channels: Channels,
    db: Session,
    owner: Owner,
) -> None:
    run_id = channels.brief(channels.create())[0]
    runner.run_inline(priced_ctx, run_id)

    decide_spend(db, run_id, approver_id=owner.id, approve=False)
    db.commit()
    run = _run(db, run_id)
    assert (run.status, run.error_code) == (
        RunStatus.CANCELED.value,
        RunStopReason.SPEND_REJECTED.value,
    )
    assert run.canceled_at is not None
    assert run.spend_decision == "rejected"
    # A stray delivery after the rejection does nothing.
    assert runner.advance(priced_ctx, run_id).outcome == Outcome.IDLE
    assert db.scalar(select(func.count()).select_from(Asset).where(Asset.run_id == run_id)) == 0
    assert db.scalar(select(func.count()).select_from(BudgetReservation)) == 0
    with pytest.raises(ConflictError):
        decide_spend(db, run_id, approver_id=owner.id, approve=True)


def test_estimate_within_the_auto_approve_limit_does_not_wait(
    priced_ctx: WorkflowContext,
    runner: Runner,
    channels: Channels,
    db: Session,
) -> None:
    run_id = channels.brief(channels.create(), auto_approve_micro_usd=10_000_000)[0]
    results = runner.run_inline(priced_ctx, run_id)
    assert results[-1].outcome == Outcome.FINISHED
    run = _run(db, run_id)
    assert run.error_code == RunStopReason.STAGE_UNAVAILABLE.value
    assert run.spend_decision is None
    assert (run.spend_estimate_micro_usd or 0) > 0


def test_estimate_above_the_remaining_budget_blocks_before_spending(
    priced_ctx: WorkflowContext,
    runner: Runner,
    channels: Channels,
    db: Session,
) -> None:
    run_id = channels.brief(
        channels.create(per_run_micro_usd=QUOTED_IMAGE), auto_approve_micro_usd=10_000_000
    )[0]
    runner.run_inline(priced_ctx, run_id)
    run = _run(db, run_id)
    assert (run.status, run.error_code) == (
        RunStatus.BLOCKED.value,
        RunStopReason.BUDGET_EXCEEDED.value,
    )
    assert db.scalar(select(func.count()).select_from(Asset).where(Asset.run_id == run_id)) == 0
    assert db.scalar(select(func.count()).select_from(BudgetReservation)) == 0


def test_brief_cap_is_enforced_across_runs_of_a_real_brief(
    priced_ctx: WorkflowContext,
    runner: Runner,
    channels: Channels,
    db: Session,
) -> None:
    first, second = channels.brief(
        channels.create(),
        count=2,
        budget_limit_micro_usd=5_000_000,
        auto_approve_micro_usd=10_000_000,
    )
    runner.run_inline(priced_ctx, first)
    run = _run(db, first)
    assert run.error_code == RunStopReason.STAGE_UNAVAILABLE.value
    spent_first = _scene_count(db, run) * IMAGE_PRICE
    # Lower the brief's cap to what the first run spent plus 1 micro-USD. Each run on its
    # own is far below its $5 per-run cap; only the shared brief account can stop run 2.
    brief = db.get_one(Brief, run.brief_id)
    brief.budget_limit_micro_usd = spent_first + 1
    db.commit()

    runner.run_inline(priced_ctx, second)
    run = _run(db, second)
    assert (run.status, run.error_code) == (
        RunStatus.BLOCKED.value,
        RunStopReason.BUDGET_EXCEEDED.value,
    )
    total = db.scalar(
        select(func.coalesce(func.sum(CostLedgerEntry.amount_micro_usd), 0)).where(
            CostLedgerEntry.kind == "commit"
        )
    )
    assert total == spent_first


def test_unknown_pricing_blocks_the_run_without_calling_the_provider(
    make_context: ContextFactory, runner: Runner, channels: Channels, db: Session
) -> None:
    # The image provider is priced per request, but an image call reports images.
    ctx = make_context(load_config(mock_image=priced(1, "request")))
    run_id = channels.brief(channels.create())[0]
    runner.run_inline(ctx, run_id)
    run = _run(db, run_id)
    assert (run.status, run.error_code) == (
        RunStatus.BLOCKED.value,
        RunStopReason.PRICING_UNKNOWN.value,
    )
    assert db.scalar(select(func.count()).select_from(Asset).where(Asset.run_id == run_id)) == 0


def test_a_retried_call_after_a_failure_takes_a_new_budget_hold(
    priced_ctx: WorkflowContext,
    runner: Runner,
    channels: Channels,
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regression: the retry must not reuse the released hold and run unguarded."""
    real_fetch = MockImage.fetch_result
    failures = iter([True])

    def flaky_fetch(
        self: MockImage, request: ImageRequest, job: ProviderJob, *, workdir: Path
    ) -> MediaResult:
        if next(failures, False):
            raise ProviderError(ProviderErrorKind.PERMANENT, "content refused", provider=self.name)
        return real_fetch(self, request, job, workdir=workdir)

    monkeypatch.setattr(MockImage, "fetch_result", flaky_fetch)
    run_id = channels.brief(channels.create(), auto_approve_micro_usd=10_000_000)[0]
    runner.run_inline(priced_ctx, run_id)
    run = _run(db, run_id)
    assert (run.status, run.error_code) == (
        RunStatus.FAILED.value,
        RunStopReason.PROVIDER_ERROR.value,
    )
    released = db.scalars(
        select(BudgetReservation).where(
            BudgetReservation.status == ReservationStatus.RELEASED.value
        )
    ).one()

    # What `/retry` (M2b) will do: back to the failed stage, then advance.
    transition_run(db, run_id, RunStatus.GENERATING)
    db.commit()
    results = runner.run_inline(priced_ctx, run_id)
    run = _run(db, run_id)
    assert run.error_code == RunStopReason.STAGE_UNAVAILABLE.value, (results, run.status)
    scenes = _scene_count(db, run)
    reservations = db.scalars(select(BudgetReservation)).all()
    committed = [r for r in reservations if r.status == ReservationStatus.COMMITTED.value]
    assert len(committed) == scenes  # every image, including the retried one, was held and paid
    retried = [r for r in committed if r.idempotency_key == released.idempotency_key + "#1"]
    assert len(retried) == 1
    total = db.scalar(
        select(func.sum(CostLedgerEntry.amount_micro_usd)).where(CostLedgerEntry.kind == "commit")
    )
    assert total == scenes * IMAGE_PRICE
    accounts = db.scalars(select(BudgetAccount)).all()
    assert all(a.reserved_micro_usd == 0 for a in accounts)  # no hold left behind
