from __future__ import annotations

import pytest
from sqlalchemy import delete, text, update
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from backend.core.errors import ConflictError
from backend.core.settings import Settings
from backend.db.locks import try_advisory_xact_lock
from backend.db.models import AuditEvent, CostLedgerEntry, User
from backend.db.session import create_db_engine
from backend.security.auth import create_owner_account
from backend.security.passwords import hash_password
from tests.integration.conftest import Owner


def test_cost_ledger_is_append_only(db: Session, owner: Owner) -> None:
    entry = CostLedgerEntry(owner_id=owner.id, kind="commit", amount_micro_usd=1_500)
    db.add(entry)
    db.commit()
    with pytest.raises(DBAPIError, match="append-only"):
        db.execute(update(CostLedgerEntry).values(amount_micro_usd=0))
    db.rollback()
    with pytest.raises(DBAPIError, match="append-only"):
        db.execute(delete(CostLedgerEntry))
    db.rollback()


def test_audit_events_are_append_only(db: Session) -> None:
    db.add(AuditEvent(actor_type="system", action="test.event"))
    db.commit()
    with pytest.raises(DBAPIError, match="append-only"):
        db.execute(update(AuditEvent).values(summary="tampered"))
    db.rollback()
    with pytest.raises(DBAPIError, match="append-only"):
        db.execute(delete(AuditEvent))
    db.rollback()


def test_email_uniqueness_is_case_insensitive(db: Session) -> None:
    definition = db.execute(
        text("SELECT indexdef FROM pg_indexes WHERE indexname = 'uq_users_email_lower'")
    ).scalar_one()
    assert "UNIQUE INDEX" in definition
    assert "lower((email)::text)" in definition


def test_single_owner_is_enforced_by_the_database(db: Session, owner: Owner) -> None:
    # Bypasses create_owner_account, as a concurrent second CLI run effectively would.
    db.add(User(email="second@example.com", password_hash=hash_password("x" * 12), role="owner"))
    with pytest.raises(IntegrityError, match="uq_users_single_owner"):
        db.commit()
    db.rollback()


def test_users_with_audit_history_cannot_be_deleted(db: Session, owner: Owner) -> None:
    db.add(AuditEvent(actor_type="user", actor_user_id=owner.id, action="test.action"))
    db.commit()
    with pytest.raises(IntegrityError, match="fk_audit_events_actor_user_id_users"):
        db.execute(delete(User).where(User.id == owner.id))
    db.rollback()


def test_only_one_owner_can_be_created(db: Session, owner: Owner) -> None:
    with pytest.raises(ConflictError):
        create_owner_account(db, email="second@example.com", password="another-long-password")


def test_check_constraints_reject_bad_enums(db: Session) -> None:
    db.add(AuditEvent(actor_type="robot", action="x"))
    with pytest.raises(IntegrityError, match="ck_audit_events_actor_type_valid"):
        db.commit()
    db.rollback()


def test_sessions_use_utc_and_statement_timeout(db: Session) -> None:
    assert db.execute(text("SHOW timezone")).scalar_one() == "UTC"
    assert db.execute(text("SHOW statement_timeout")).scalar_one() == "30s"


def test_advisory_lock_is_exclusive_until_commit(session_factory: sessionmaker[Session]) -> None:
    with session_factory() as first, session_factory() as second:
        assert try_advisory_xact_lock(first, "youagent.test.lock") is True
        assert try_advisory_xact_lock(second, "youagent.test.lock") is False
        assert try_advisory_xact_lock(second, "youagent.other.lock") is True
        first.commit()
        second.rollback()
        assert try_advisory_xact_lock(second, "youagent.test.lock") is True
        second.rollback()


UNINDEXED_FOREIGN_KEYS = text(
    """
    SELECT c.conrelid::regclass::text AS table_name, c.conname
    FROM pg_constraint c
    WHERE c.contype = 'f'
      AND c.connamespace = 'public'::regnamespace
      AND NOT EXISTS (
        SELECT 1 FROM pg_index i
        WHERE i.indrelid = c.conrelid
          AND i.indpred IS NULL
          AND (i.indkey::int2[])[0:cardinality(c.conkey) - 1] = c.conkey
      )
    ORDER BY 1, 2
    """
)


def test_every_foreign_key_is_indexed(db: Session) -> None:
    """CLAUDE.md: index foreign keys (cascades and joins must not scan whole tables)."""
    assert db.execute(UNINDEXED_FOREIGN_KEYS).all() == []


def test_migration_engine_has_no_statement_timeout(settings: Settings) -> None:
    engine = create_db_engine(settings, statement_timeout_ms=0)
    try:
        with engine.connect() as conn:
            assert conn.execute(text("SHOW statement_timeout")).scalar_one() == "0"
    finally:
        engine.dispose()
