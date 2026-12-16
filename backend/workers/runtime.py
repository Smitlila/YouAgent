"""Per-process worker resources (created lazily, reset after fork)."""

from __future__ import annotations

import threading

from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from backend.core.settings import get_settings
from backend.db.session import create_db_engine, create_session_factory

_lock = threading.Lock()
_engine: Engine | None = None
_factory: sessionmaker[Session] | None = None


def session_factory() -> sessionmaker[Session]:
    global _engine, _factory  # noqa: PLW0603 - lazily initialized process singleton
    with _lock:
        if _factory is None:
            _engine = create_db_engine(get_settings())
            _factory = create_session_factory(_engine)
        return _factory


def reset_after_fork() -> None:
    """Drop inherited pool connections in a forked child (SQLAlchemy guidance)."""
    global _engine, _factory
    with _lock:
        if _engine is not None:
            _engine.dispose(close=False)
        _engine, _factory = None, None


def shutdown() -> None:
    global _engine, _factory
    with _lock:
        if _engine is not None:
            _engine.dispose()
        _engine, _factory = None, None
