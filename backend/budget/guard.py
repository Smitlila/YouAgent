"""BudgetGuard: reserve → call → reconcile, for every priced provider call (D-014, spec §08).

Accounts (one row per owner, scope and period): `monthly:YYYY-MM`, `daily:YYYY-MM-DD` (UTC),
`brief:<id>` (only when the brief sets a limit) and `run:<id>`. A reservation locks every
relevant account row **in one transaction, in a fixed order** (by primary key) and succeeds
only if each has headroom (`limit - reserved - committed >= amount`). Concurrent callers
therefore serialize on the rows and can never overspend; a fixed lock order avoids
deadlocks.

Ledger semantics (`cost_ledger`, append-only): `reserve` (+estimate held), `commit` (the
actual charge; the hold is released at the same time), `release` (+estimate, hold released
with no charge). Spent = Σ commit; held = estimates of reservations still `reserved` or
`unknown`. An `unknown` outcome stays held until it is reconciled (spec §08).

Zero-cost calls (all mock providers) are not persisted: nothing is held or charged.
"""

from __future__ import annotations

import calendar
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from backend.budget.pricing import Pricing, Usage, with_retry_margin
from backend.core.clock import utcnow
from backend.core.errors import BudgetExceededError, ConflictError, NotFoundError
from backend.core.logging import get_logger
from backend.db.models import (
    Brief,
    BudgetAccount,
    BudgetReservation,
    Channel,
    ChannelProfile,
    CostLedgerEntry,
    WorkflowRun,
)
from backend.domain.enums import BudgetScope, LedgerKind, ReservationStatus

log = get_logger(__name__)

# Spec §01/§08 defaults, used when a channel has no profile yet.
DEFAULT_MONTHLY_LIMIT_MICRO_USD = 150_000_000
DEFAULT_PER_RUN_LIMIT_MICRO_USD = 5_000_000
_SCOPE_ORDER = (BudgetScope.MONTHLY, BudgetScope.DAILY, BudgetScope.BRIEF, BudgetScope.RUN)
_SETTLED = frozenset({ReservationStatus.COMMITTED.value, ReservationStatus.RELEASED.value})


def _existing_ref(
    scope: SpendScope, key: str, provider: str, existing: BudgetReservation
) -> ReservationRef:
    """A repeated reserve returns the original hold, unless that hold was released.

    A released hold means the call definitely did not happen; a new call needs a new hold.
    Handing back the released one would let the call run unguarded and leave its real
    cost unrecorded (settling a settled reservation is a no-op), so it is refused.
    """
    if existing.status == ReservationStatus.RELEASED.value:
        raise ConflictError(
            "This reservation key was already released; a new call needs a new key.",
            details={"idempotency_key": key},
        )
    return ReservationRef(scope, key, provider, existing.estimate_micro_usd, existing.id)


@dataclass(frozen=True, slots=True)
class SpendScope:
    owner_id: uuid.UUID
    run_id: uuid.UUID


@dataclass(frozen=True, slots=True)
class ReservationRef:
    scope: SpendScope
    idempotency_key: str
    provider: str
    amount_micro_usd: int
    id: uuid.UUID | None  # None for zero-cost calls, which are not persisted


@dataclass(frozen=True, slots=True)
class AccountLimit:
    scope: BudgetScope
    period_key: str
    limit_micro_usd: int


def daily_limit(monthly_micro_usd: int, now: datetime) -> int:
    """Monthly limit ÷ days in the month x 1.5 (D-014), rounded down."""
    days = calendar.monthrange(now.year, now.month)[1]
    return monthly_micro_usd * 3 // (2 * days)


class BudgetGuard:
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *,
        retry_margin_pct: int,
        clock: Callable[[], datetime] = utcnow,
    ) -> None:
        self._sessions = session_factory
        self._retry_margin_pct = retry_margin_pct
        self._clock = clock

    # ------------------------------------------------------------------ estimates
    def quote(self, pricing: Pricing, usage: Usage) -> int:
        """Amount to reserve for a call: its priced usage plus the retry margin."""
        return with_retry_margin(pricing.cost_micro_usd(usage), self._retry_margin_pct)

    def limits(self, session: Session, scope: SpendScope) -> list[AccountLimit]:
        run = session.get(WorkflowRun, scope.run_id)
        if run is None:
            raise NotFoundError("Run not found.", details={"run_id": str(scope.run_id)})
        brief = session.get_one(Brief, run.brief_id)
        profile = session.scalar(
            select(ChannelProfile).where(ChannelProfile.channel_id == run.channel_id)
        )
        per_run = profile.per_run_budget_micro_usd if profile else DEFAULT_PER_RUN_LIMIT_MICRO_USD
        # The monthly and daily accounts are owner-wide (D-014), while budgets are set per
        # channel: use the smallest one, so no channel's cap is ever exceeded and the limit
        # does not depend on which channel happened to reserve last.
        smallest = session.scalar(
            select(func.min(ChannelProfile.monthly_budget_micro_usd))
            .join(Channel, Channel.id == ChannelProfile.channel_id)
            .where(Channel.owner_id == scope.owner_id)
        )
        monthly = DEFAULT_MONTHLY_LIMIT_MICRO_USD if smallest is None else smallest
        now = self._clock()
        limits = [
            AccountLimit(BudgetScope.MONTHLY, now.strftime("%Y-%m"), monthly),
            AccountLimit(BudgetScope.DAILY, now.strftime("%Y-%m-%d"), daily_limit(monthly, now)),
        ]
        if brief.budget_limit_micro_usd is not None:
            limits.append(
                AccountLimit(BudgetScope.BRIEF, str(brief.id), brief.budget_limit_micro_usd)
            )
        limits.append(AccountLimit(BudgetScope.RUN, str(run.id), per_run))
        return limits

    def remaining(self, scope: SpendScope) -> dict[BudgetScope, int]:
        """Headroom per scope right now (read-only; reservations are what enforce)."""
        with self._sessions() as session:
            result: dict[BudgetScope, int] = {}
            for item in self.limits(session, scope):
                account = session.scalar(
                    select(BudgetAccount).where(
                        BudgetAccount.owner_id == scope.owner_id,
                        BudgetAccount.scope == item.scope.value,
                        BudgetAccount.period_key == item.period_key,
                    )
                )
                used = (account.reserved_micro_usd + account.committed_micro_usd) if account else 0
                result[item.scope] = item.limit_micro_usd - used
            return result

    # ---------------------------------------------------------------- reservation
    def _lock_accounts(
        self, session: Session, owner_id: uuid.UUID, limits: list[AccountLimit]
    ) -> list[BudgetAccount]:
        ordered = sorted(limits, key=lambda item: _SCOPE_ORDER.index(item.scope))
        for item in ordered:
            session.execute(
                insert(BudgetAccount)
                .values(
                    owner_id=owner_id,
                    scope=item.scope.value,
                    period_key=item.period_key,
                    limit_micro_usd=item.limit_micro_usd,
                )
                .on_conflict_do_nothing(index_elements=["owner_id", "scope", "period_key"])
            )
        keys = {(item.scope.value, item.period_key): item for item in ordered}
        accounts = list(
            session.scalars(
                select(BudgetAccount)
                .where(
                    BudgetAccount.owner_id == owner_id,
                    BudgetAccount.scope.in_({s for s, _ in keys}),
                    BudgetAccount.period_key.in_({p for _, p in keys}),
                )
                .order_by(BudgetAccount.id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        )
        accounts = [a for a in accounts if (a.scope, a.period_key) in keys]
        for account in accounts:  # the owner's current settings always apply
            account.limit_micro_usd = keys[(account.scope, account.period_key)].limit_micro_usd
        return accounts

    def reserve(
        self,
        scope: SpendScope,
        *,
        provider: str,
        model: str,
        amount_micro_usd: int,
        idempotency_key: str,
        step_attempt_id: uuid.UUID | None = None,
    ) -> ReservationRef:
        """Hold `amount` against every account, or raise `budget_exceeded`. Idempotent."""
        if amount_micro_usd < 0:
            raise ValueError("amount must be non-negative")
        if amount_micro_usd == 0:
            return ReservationRef(scope, idempotency_key, provider, 0, None)
        try:
            return self._reserve(
                scope, provider=provider, model=model, amount=amount_micro_usd,
                key=idempotency_key, step_attempt_id=step_attempt_id,
            )  # fmt: skip
        except IntegrityError:
            # A concurrent call reserved the same key first; return that reservation.
            with self._sessions() as session:
                existing = session.scalars(
                    select(BudgetReservation).where(
                        BudgetReservation.idempotency_key == idempotency_key
                    )
                ).one()
                return _existing_ref(scope, idempotency_key, provider, existing)

    def _reserve(
        self,
        scope: SpendScope,
        *,
        provider: str,
        model: str,
        amount: int,
        key: str,
        step_attempt_id: uuid.UUID | None,
    ) -> ReservationRef:
        with self._sessions() as session, session.begin():
            existing = session.scalar(
                select(BudgetReservation).where(BudgetReservation.idempotency_key == key)
            )
            if existing is not None:
                return _existing_ref(scope, key, provider, existing)
            accounts = self._lock_accounts(session, scope.owner_id, self.limits(session, scope))
            for account in accounts:
                headroom = (
                    account.limit_micro_usd
                    - account.reserved_micro_usd
                    - account.committed_micro_usd
                )
                if amount > headroom:
                    raise BudgetExceededError(
                        f"The {account.scope} budget cannot cover this call.",
                        details={
                            "scope": account.scope,
                            "period": account.period_key,
                            "requested_micro_usd": amount,
                            "remaining_micro_usd": max(0, headroom),
                        },
                    )
            for account in accounts:
                account.reserved_micro_usd += amount
            reservation = BudgetReservation(
                owner_id=scope.owner_id,
                run_id=scope.run_id,
                step_attempt_id=step_attempt_id,
                provider=provider,
                model=model,
                estimate_micro_usd=amount,
                status=ReservationStatus.RESERVED.value,
                account_ids=[a.id for a in accounts],
                idempotency_key=key,
            )
            session.add(reservation)
            session.flush()
            session.add(
                CostLedgerEntry(
                    owner_id=scope.owner_id,
                    reservation_id=reservation.id,
                    run_id=scope.run_id,
                    kind=LedgerKind.RESERVE.value,
                    amount_micro_usd=amount,
                    provider=provider,
                )
            )
            return ReservationRef(scope, key, provider, amount, reservation.id)

    # ------------------------------------------------------------- reconciliation
    def _settle(
        self,
        ref: ReservationRef,
        *,
        actual: int | None,
        external_job_id: str | None,
        note: str | None,
    ) -> None:
        if ref.id is None:
            raise ValueError("a zero-cost reservation has nothing to settle")
        with self._sessions() as session, session.begin():
            reservation = session.scalars(
                select(BudgetReservation)
                .where(BudgetReservation.id == ref.id)
                .with_for_update()
                .execution_options(populate_existing=True)
            ).one()
            if reservation.status in _SETTLED:
                return  # already reconciled: idempotent
            accounts = session.scalars(
                select(BudgetAccount)
                .where(BudgetAccount.id.in_(reservation.account_ids))
                .order_by(BudgetAccount.id)
                .with_for_update()
                .execution_options(populate_existing=True)
            ).all()
            for account in accounts:
                account.reserved_micro_usd -= reservation.estimate_micro_usd
                if actual is not None:
                    account.committed_micro_usd += actual
            reservation.status = (
                ReservationStatus.RELEASED.value
                if actual is None
                else ReservationStatus.COMMITTED.value
            )
            reservation.actual_micro_usd = actual
            reservation.external_job_id = external_job_id or reservation.external_job_id
            reservation.reconciled_at = self._clock()
            session.add(
                CostLedgerEntry(
                    owner_id=reservation.owner_id,
                    reservation_id=reservation.id,
                    run_id=reservation.run_id,
                    kind=(LedgerKind.RELEASE if actual is None else LedgerKind.COMMIT).value,
                    amount_micro_usd=reservation.estimate_micro_usd if actual is None else actual,
                    provider=reservation.provider,
                    external_job_id=reservation.external_job_id,
                    note=note,
                )
            )
            if actual is not None and actual > reservation.estimate_micro_usd:
                log.warning(
                    "budget_overrun",
                    reservation_id=str(reservation.id),
                    estimate_micro_usd=reservation.estimate_micro_usd,
                    actual_micro_usd=actual,
                )

    def commit(
        self,
        ref: ReservationRef,
        *,
        actual_micro_usd: int,
        external_job_id: str | None = None,
        note: str | None = None,
    ) -> None:
        """Record the actual charge and release the hold."""
        if actual_micro_usd < 0:
            raise ValueError("actual charge must be non-negative")
        if ref.id is None:
            if actual_micro_usd:
                self._commit_unreserved(ref, actual_micro_usd, external_job_id)
            return
        self._settle(ref, actual=actual_micro_usd, external_job_id=external_job_id, note=note)

    def release(self, ref: ReservationRef, *, note: str) -> None:
        """Release the hold with no charge (the call definitely did not happen)."""
        if ref.id is not None:
            self._settle(ref, actual=None, external_job_id=None, note=note)

    def mark_unknown(self, ref: ReservationRef, *, note: str) -> None:
        """The outcome is ambiguous: keep the hold until it is reconciled (spec §08)."""
        if ref.id is None:
            return
        with self._sessions() as session, session.begin():
            reservation = session.get_one(BudgetReservation, ref.id, with_for_update=True)
            if reservation.status == ReservationStatus.RESERVED.value:
                reservation.status = ReservationStatus.UNKNOWN.value
                log.warning("budget_outcome_unknown", reservation_id=str(ref.id), note=note[:200])

    def _commit_unreserved(self, ref: ReservationRef, actual: int, job_id: str | None) -> None:
        """A call estimated at $0 that was charged anyway: record it truthfully."""
        with self._sessions() as session, session.begin():
            accounts = self._lock_accounts(
                session, ref.scope.owner_id, self.limits(session, ref.scope)
            )
            for account in accounts:
                account.committed_micro_usd += actual
            reservation = BudgetReservation(
                owner_id=ref.scope.owner_id,
                run_id=ref.scope.run_id,
                provider=ref.provider,
                estimate_micro_usd=0,
                actual_micro_usd=actual,
                status=ReservationStatus.COMMITTED.value,
                account_ids=[a.id for a in accounts],
                idempotency_key=ref.idempotency_key,
                external_job_id=job_id,
                reconciled_at=self._clock(),
            )
            session.add(reservation)
            session.flush()
            session.add(
                CostLedgerEntry(
                    owner_id=ref.scope.owner_id,
                    reservation_id=reservation.id,
                    run_id=ref.scope.run_id,
                    kind=LedgerKind.COMMIT.value,
                    amount_micro_usd=actual,
                    provider=ref.provider,
                    external_job_id=job_id,
                    note="charged without a reservation (estimated at $0)",
                )
            )
            log.warning("budget_unreserved_charge", actual_micro_usd=actual)
