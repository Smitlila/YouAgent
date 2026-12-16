"""PostgreSQL advisory locks for single-execution guarantees (D-008)."""

from __future__ import annotations

import hashlib

from sqlalchemy import func, select
from sqlalchemy.orm import Session


def lock_key(name: str) -> int:
    """Stable signed 64-bit key derived from a lock name."""
    return int.from_bytes(hashlib.sha256(name.encode()).digest()[:8], "big", signed=True)


def try_advisory_xact_lock(session: Session, name: str) -> bool:
    """Try to take a transaction-scoped advisory lock; released at commit/rollback."""
    return bool(
        session.execute(select(func.pg_try_advisory_xact_lock(lock_key(name)))).scalar_one()
    )
