"""PostgreSQL advisory locks for single-execution guarantees (D-008, D-030).

Transaction-scoped locks (`*_xact_*`) are released at commit or rollback. Session-scoped
locks survive a rollback and are released explicitly or when the connection closes, which
is what makes them suitable as a liveness signal: PostgreSQL drops them as soon as a
crashed worker's connection goes away.
"""

from __future__ import annotations

import hashlib

from sqlalchemy import Connection, func, select
from sqlalchemy.orm import Session


def lock_key(name: str) -> int:
    """Stable signed 64-bit key derived from a lock name."""
    return int.from_bytes(hashlib.sha256(name.encode()).digest()[:8], "big", signed=True)


def try_advisory_xact_lock(session: Session, name: str) -> bool:
    """Try to take a transaction-scoped advisory lock; released at commit/rollback."""
    return bool(
        session.execute(select(func.pg_try_advisory_xact_lock(lock_key(name)))).scalar_one()
    )


def advisory_xact_lock(session: Session, name: str) -> None:
    """Take a transaction-scoped advisory lock, waiting for it if needed."""
    session.execute(select(func.pg_advisory_xact_lock(lock_key(name))))


def try_advisory_session_lock(conn: Connection, name: str) -> bool:
    """Try to take a session-scoped advisory lock on this connection."""
    return bool(conn.execute(select(func.pg_try_advisory_lock(lock_key(name)))).scalar_one())


def advisory_session_unlock(conn: Connection, name: str) -> bool:
    """Release a session-scoped advisory lock; False if this session did not hold it."""
    return bool(conn.execute(select(func.pg_advisory_unlock(lock_key(name)))).scalar_one())
