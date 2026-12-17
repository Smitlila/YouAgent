"""Read-only budget summary for the dashboard and `GET /budget` (spec §08).

Spent = Σ ledger `commit` (+ `adjust`) in the period; held = estimates of reservations that
are still `reserved` or `unknown`. Limits follow BudgetGuard exactly (owner-wide monthly
limit = the smallest channel monthly budget, else the spec default; daily = an even share).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.budget.guard import DEFAULT_MONTHLY_LIMIT_MICRO_USD, daily_limit
from backend.db.models import BudgetReservation, Channel, ChannelProfile, CostLedgerEntry
from backend.domain.enums import LedgerKind, ReservationStatus

_SPENT = (LedgerKind.COMMIT.value, LedgerKind.ADJUST.value)
_HELD = (ReservationStatus.RESERVED.value, ReservationStatus.UNKNOWN.value)


@dataclass(frozen=True, slots=True)
class ProviderSpend:
    provider: str
    spent_micro_usd: int


@dataclass(frozen=True, slots=True)
class BudgetSummary:
    month: str
    day: str
    monthly_limit_micro_usd: int
    daily_limit_micro_usd: int
    spent_month_micro_usd: int
    spent_today_micro_usd: int
    held_micro_usd: int
    unknown_outcomes: int
    by_provider: tuple[ProviderSpend, ...]

    @property
    def remaining_month_micro_usd(self) -> int:
        return self.monthly_limit_micro_usd - self.spent_month_micro_usd - self.held_micro_usd

    @property
    def remaining_today_micro_usd(self) -> int:
        return self.daily_limit_micro_usd - self.spent_today_micro_usd - self.held_micro_usd


def _spent_since(session: Session, owner_id: uuid.UUID, since: datetime) -> int:
    total = session.scalar(
        select(func.coalesce(func.sum(CostLedgerEntry.amount_micro_usd), 0)).where(
            CostLedgerEntry.owner_id == owner_id,
            CostLedgerEntry.kind.in_(_SPENT),
            CostLedgerEntry.created_at >= since,
        )
    )
    return int(total or 0)


def budget_summary(session: Session, owner_id: uuid.UUID, *, now: datetime) -> BudgetSummary:
    smallest = session.scalar(
        select(func.min(ChannelProfile.monthly_budget_micro_usd))
        .join(Channel, Channel.id == ChannelProfile.channel_id)
        .where(Channel.owner_id == owner_id)
    )
    monthly = DEFAULT_MONTHLY_LIMIT_MICRO_USD if smallest is None else int(smallest)
    month_start = datetime(now.year, now.month, 1, tzinfo=UTC)
    day_start = datetime(now.year, now.month, now.day, tzinfo=UTC)
    held_row = session.execute(
        select(
            func.coalesce(func.sum(BudgetReservation.estimate_micro_usd), 0),
            func.count().filter(BudgetReservation.status == ReservationStatus.UNKNOWN.value),
        ).where(BudgetReservation.owner_id == owner_id, BudgetReservation.status.in_(_HELD))
    ).one()
    providers = session.execute(
        select(CostLedgerEntry.provider, func.sum(CostLedgerEntry.amount_micro_usd))
        .where(
            CostLedgerEntry.owner_id == owner_id,
            CostLedgerEntry.kind.in_(_SPENT),
            CostLedgerEntry.created_at >= month_start,
        )
        .group_by(CostLedgerEntry.provider)
        .order_by(CostLedgerEntry.provider)
    ).all()
    return BudgetSummary(
        month=now.strftime("%Y-%m"),
        day=now.strftime("%Y-%m-%d"),
        monthly_limit_micro_usd=monthly,
        daily_limit_micro_usd=daily_limit(monthly, now),
        spent_month_micro_usd=_spent_since(session, owner_id, month_start),
        spent_today_micro_usd=_spent_since(session, owner_id, day_start),
        held_micro_usd=int(held_row[0] or 0),
        unknown_outcomes=int(held_row[1] or 0),
        by_provider=tuple(ProviderSpend(p or "unknown", int(s or 0)) for p, s in providers),
    )
