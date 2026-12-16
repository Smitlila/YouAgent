"""Budget accounts, reservations and the append-only cost ledger (D-014)."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    ARRAY,
    BigInteger,
    CheckConstraint,
    ForeignKey,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from backend.db.base import Model, enum_check, non_negative
from backend.domain.enums import BudgetScope, LedgerKind, ReservationStatus


class BudgetAccount(Model):
    __tablename__ = "budget_accounts"
    __table_args__ = (
        UniqueConstraint("owner_id", "scope", "period_key"),
        enum_check("scope", BudgetScope),
        non_negative("limit_micro_usd"),
        non_negative("reserved_micro_usd"),
        non_negative("committed_micro_usd"),
    )

    owner_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    scope: Mapped[str] = mapped_column(String(16))
    period_key: Mapped[str] = mapped_column(String(64))
    limit_micro_usd: Mapped[int] = mapped_column(BigInteger)
    reserved_micro_usd: Mapped[int] = mapped_column(BigInteger, default=0)
    committed_micro_usd: Mapped[int] = mapped_column(BigInteger, default=0)


class BudgetReservation(Model):
    """An open or settled spend reservation spanning one or more accounts."""

    __tablename__ = "budget_reservations"
    __table_args__ = (
        enum_check("status", ReservationStatus),
        non_negative("estimate_micro_usd"),
        CheckConstraint(
            "actual_micro_usd IS NULL OR actual_micro_usd >= 0", name="actual_non_negative"
        ),
    )

    owner_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), index=True
    )
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("workflow_runs.id", ondelete="SET NULL"), index=True
    )
    step_attempt_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("step_attempts.id", ondelete="SET NULL"), index=True
    )
    provider: Mapped[str] = mapped_column(String(64))
    model: Mapped[str | None] = mapped_column(String(128))
    estimate_micro_usd: Mapped[int] = mapped_column(BigInteger)
    actual_micro_usd: Mapped[int | None] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(
        String(16), default=ReservationStatus.RESERVED.value, index=True
    )
    external_job_id: Mapped[str | None] = mapped_column(String(256))
    account_ids: Mapped[list[uuid.UUID]] = mapped_column(
        ARRAY(Uuid(as_uuid=True)), default=list, server_default=text("'{}'::uuid[]")
    )
    idempotency_key: Mapped[str] = mapped_column(String(128), unique=True)
    reconciled_at: Mapped[datetime | None]


class CostLedgerEntry(Model):
    """Append-only (enforced by a database trigger). Amounts are signed micro-USD."""

    __tablename__ = "cost_ledger"
    __table_args__ = (enum_check("kind", LedgerKind),)

    owner_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), index=True
    )
    reservation_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("budget_reservations.id", ondelete="RESTRICT"), index=True
    )
    # RESTRICT, not SET NULL: nulling would be an UPDATE, which the append-only trigger rejects.
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("workflow_runs.id", ondelete="RESTRICT"), index=True
    )
    kind: Mapped[str] = mapped_column(String(16))
    amount_micro_usd: Mapped[int] = mapped_column(BigInteger)
    provider: Mapped[str | None] = mapped_column(String(64))
    external_job_id: Mapped[str | None] = mapped_column(String(256))
    note: Mapped[str | None] = mapped_column(Text)
