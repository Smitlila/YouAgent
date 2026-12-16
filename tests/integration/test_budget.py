"""M2a acceptance: budget reservations (D-014, spec §08) against real PostgreSQL."""

from __future__ import annotations

import threading
import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from backend.budget.guard import BudgetGuard, ReservationRef, SpendScope
from backend.budget.pricing import PriceComponent, PriceUnit, Pricing
from backend.core.errors import BudgetExceededError, ConflictError, PricingUnknownError
from backend.db.models import (
    Brief,
    BudgetAccount,
    BudgetReservation,
    Channel,
    ChannelProfile,
    CostLedgerEntry,
    WorkflowRun,
)
from backend.domain.enums import BudgetScope, ReservationStatus
from tests.integration.conftest import Owner

DOLLAR = 1_000_000
NOW = datetime(2026, 12, 16, 12, tzinfo=UTC)


def guard(session_factory: sessionmaker[Session], margin: int = 0) -> BudgetGuard:
    return BudgetGuard(session_factory, retry_margin_pct=margin, clock=lambda: NOW)


def make_runs(
    db: Session,
    owner: Owner,
    *,
    runs: int = 1,
    monthly: int = 150 * DOLLAR,
    per_run: int = 5 * DOLLAR,
    brief_limit: int | None = None,
) -> list[SpendScope]:
    channel = Channel(owner_id=owner.id, name="budget")
    db.add(channel)
    db.flush()
    db.add(
        ChannelProfile(
            channel_id=channel.id,
            monthly_budget_micro_usd=monthly,
            per_run_budget_micro_usd=per_run,
        )
    )
    brief = Brief(
        channel_id=channel.id,
        created_by_id=owner.id,
        prompt="p",
        language="en",
        target_seconds=45,
        count=runs,
        budget_limit_micro_usd=brief_limit,
    )
    db.add(brief)
    db.flush()
    scopes = []
    for sequence in range(1, runs + 1):
        run = WorkflowRun(brief_id=brief.id, channel_id=channel.id, sequence=sequence)
        db.add(run)
        db.flush()
        scopes.append(SpendScope(owner_id=owner.id, run_id=run.id))
    db.commit()
    return scopes


def reserve(
    g: BudgetGuard, scope: SpendScope, amount: int, key: str | None = None
) -> ReservationRef:
    return g.reserve(
        scope,
        provider="test-provider",
        model="m",
        amount_micro_usd=amount,
        idempotency_key=key or uuid.uuid4().hex,
    )


def test_fifty_concurrent_reservations_never_overspend(
    db: Session, owner: Owner, session_factory: sessionmaker[Session]
) -> None:
    # Cap: $10 per run (the monthly budget is large enough that its daily share of $48 does
    # not bind); 50 callers each want $1 at the same moment.
    scope = make_runs(db, owner, monthly=1_000 * DOLLAR, per_run=10 * DOLLAR)[0]
    g = guard(session_factory)
    barrier = threading.Barrier(50)
    results: list[str] = []
    lock = threading.Lock()

    def attempt() -> None:
        barrier.wait()
        try:
            reserve(g, scope, DOLLAR)
            outcome = "reserved"
        except BudgetExceededError:
            outcome = "refused"
        with lock:
            results.append(outcome)

    threads = [threading.Thread(target=attempt) for _ in range(50)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)

    assert results.count("reserved") == 10
    assert results.count("refused") == 40
    run_account = db.scalars(
        select(BudgetAccount).where(BudgetAccount.scope == BudgetScope.RUN.value)
    ).one()
    assert run_account.reserved_micro_usd == 10 * DOLLAR == run_account.limit_micro_usd
    assert db.scalar(select(func.count()).select_from(BudgetReservation)) == 10
    ledger = db.scalar(select(func.sum(CostLedgerEntry.amount_micro_usd)))
    assert ledger == 10 * DOLLAR


def test_brief_cap_is_enforced_across_its_runs(
    db: Session, owner: Owner, session_factory: sessionmaker[Session]
) -> None:
    first, second = make_runs(db, owner, runs=2, brief_limit=5 * DOLLAR)
    g = guard(session_factory)
    reserve(g, first, 3 * DOLLAR)
    with pytest.raises(BudgetExceededError) as raised:
        reserve(g, second, 3 * DOLLAR)  # each run is under its own $5 cap; together over $5
    assert raised.value.details["scope"] == "brief"
    assert raised.value.details["remaining_micro_usd"] == 2 * DOLLAR
    reserve(g, second, 2 * DOLLAR)


def test_monthly_and_daily_caps_apply(
    db: Session, owner: Owner, session_factory: sessionmaker[Session]
) -> None:
    scope = make_runs(db, owner, monthly=31 * DOLLAR, per_run=100 * DOLLAR)[0]
    g = guard(session_factory)
    # Daily cap = $31 / 31 days x 1.5 = $1.50
    with pytest.raises(BudgetExceededError) as raised:
        reserve(g, scope, 2 * DOLLAR)
    assert raised.value.details["scope"] == "daily"
    remaining = g.remaining(scope)
    assert remaining[BudgetScope.DAILY] == 1_500_000
    assert remaining[BudgetScope.MONTHLY] == 31 * DOLLAR


def test_commit_release_and_unknown_settle_the_hold(
    db: Session, owner: Owner, session_factory: sessionmaker[Session]
) -> None:
    scope = make_runs(db, owner)[0]
    g = guard(session_factory, margin=20)
    images = Pricing(components=(PriceComponent(unit=PriceUnit.IMAGE, rate_micro_usd=50_000),))
    amount = g.quote(images, {PriceUnit.IMAGE: 2})
    assert amount == 120_000  # $0.10 + 20 % retry margin
    committed = reserve(g, scope, amount, key="a")
    released = reserve(g, scope, amount, key="b")
    unknown = reserve(g, scope, amount, key="c")
    g.commit(committed, actual_micro_usd=100_000, external_job_id="job-1")
    g.commit(committed, actual_micro_usd=100_000)  # idempotent
    g.release(released, note="never submitted")
    g.mark_unknown(unknown, note="timed out after sending")

    run_account = db.scalars(
        select(BudgetAccount).where(BudgetAccount.scope == BudgetScope.RUN.value)
    ).one()
    db.refresh(run_account)
    assert run_account.committed_micro_usd == 100_000
    assert run_account.reserved_micro_usd == amount  # the unknown outcome stays held
    statuses = dict(
        db.execute(select(BudgetReservation.idempotency_key, BudgetReservation.status)).all()
    )
    assert statuses == {
        "a": ReservationStatus.COMMITTED.value,
        "b": ReservationStatus.RELEASED.value,
        "c": ReservationStatus.UNKNOWN.value,
    }
    kinds = sorted(db.scalars(select(CostLedgerEntry.kind)).all())
    assert kinds == ["commit", "release", "reserve", "reserve", "reserve"]
    # An unknown outcome can still be reconciled later.
    g.commit(unknown, actual_micro_usd=90_000)
    db.refresh(run_account)
    assert (run_account.reserved_micro_usd, run_account.committed_micro_usd) == (0, 190_000)


def test_reserve_is_idempotent_per_key(
    db: Session, owner: Owner, session_factory: sessionmaker[Session]
) -> None:
    scope = make_runs(db, owner)[0]
    g = guard(session_factory)
    first = reserve(g, scope, DOLLAR, key="same")
    again = reserve(g, scope, DOLLAR, key="same")
    assert first.id == again.id
    # Held once per account (monthly, daily, run; this brief sets no limit), not twice.
    assert db.scalar(select(func.sum(BudgetAccount.reserved_micro_usd))) == 3 * DOLLAR


def test_zero_cost_calls_hold_nothing(
    db: Session, owner: Owner, session_factory: sessionmaker[Session]
) -> None:
    scope = make_runs(db, owner)[0]
    g = guard(session_factory)
    ref = reserve(g, scope, 0)
    g.commit(ref, actual_micro_usd=0)
    assert ref.id is None
    assert db.scalar(select(func.count()).select_from(BudgetReservation)) == 0
    # A $0 estimate that was charged anyway is still recorded truthfully.
    g.commit(reserve(g, scope, 0, key="surprise"), actual_micro_usd=7)
    assert db.scalar(select(func.sum(CostLedgerEntry.amount_micro_usd))) == 7


def test_unknown_pricing_blocks_before_any_reservation(
    db: Session, owner: Owner, session_factory: sessionmaker[Session]
) -> None:
    make_runs(db, owner)
    g = guard(session_factory)
    requests_only = Pricing(components=(PriceComponent(unit=PriceUnit.REQUEST, rate_micro_usd=1),))
    with pytest.raises(PricingUnknownError):
        g.quote(requests_only, {PriceUnit.IMAGE: 1})
    assert db.scalar(select(func.count()).select_from(BudgetReservation)) == 0


def test_negative_amounts_are_rejected(
    db: Session, owner: Owner, session_factory: sessionmaker[Session]
) -> None:
    scope = make_runs(db, owner)[0]
    g = guard(session_factory)
    with pytest.raises(ValueError, match="non-negative"):
        reserve(g, scope, -1)
    with pytest.raises(ValueError, match="non-negative"):
        g.commit(reserve(g, scope, 1), actual_micro_usd=-1)


def test_a_released_key_cannot_be_reserved_again(
    db: Session, owner: Owner, session_factory: sessionmaker[Session]
) -> None:
    scope = make_runs(db, owner)[0]
    g = guard(session_factory)
    g.release(reserve(g, scope, DOLLAR, key="once"), note="refused by provider")
    with pytest.raises(ConflictError):
        reserve(g, scope, DOLLAR, key="once")


def test_owner_wide_caps_use_the_smallest_channel_budget(
    db: Session, owner: Owner, session_factory: sessionmaker[Session]
) -> None:
    generous = make_runs(db, owner, monthly=310 * DOLLAR, per_run=100 * DOLLAR)[0]
    make_runs(db, owner, monthly=31 * DOLLAR)  # a second channel with a smaller budget
    remaining = guard(session_factory).remaining(generous)
    # The $31 channel's cap applies to the shared monthly and daily accounts ($1.50/day).
    assert remaining[BudgetScope.MONTHLY] == 31 * DOLLAR
    assert remaining[BudgetScope.DAILY] == 1_500_000
    with pytest.raises(BudgetExceededError):
        reserve(guard(session_factory), generous, 2 * DOLLAR)
