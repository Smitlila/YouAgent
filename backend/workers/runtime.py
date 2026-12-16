"""Per-process worker resources (created lazily, reset after fork, closed on shutdown).

Database pools must never be shared across a fork, so every resource is created on first
use inside the process that uses it. `reset_after_fork` drops anything inherited from the
parent, and `shutdown` closes it all at worker exit.
"""

from __future__ import annotations

import threading

from langgraph.checkpoint.postgres import PostgresSaver
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from backend.budget.guard import BudgetGuard
from backend.core.settings import get_settings
from backend.db.session import create_db_engine, create_session_factory
from backend.providers.registry import ProviderRegistry
from backend.providers.storage.s3 import S3Storage
from backend.workflows.checkpointer import CheckpointerPool, create_checkpointer_pool
from backend.workflows.context import WorkflowContext

_lock = threading.RLock()
_engine: Engine | None = None
_factory: sessionmaker[Session] | None = None
_context: WorkflowContext | None = None
_pool: CheckpointerPool | None = None
_saver: PostgresSaver | None = None


def engine() -> Engine:
    global _engine  # noqa: PLW0603 - lazily initialized process singleton
    with _lock:
        if _engine is None:
            _engine = create_db_engine(get_settings())
        return _engine


def session_factory() -> sessionmaker[Session]:
    global _factory  # noqa: PLW0603
    with _lock:
        if _factory is None:
            _factory = create_session_factory(engine())
        return _factory


def workflow_context() -> WorkflowContext:
    global _context  # noqa: PLW0603
    with _lock:
        if _context is None:
            settings = get_settings()
            registry = ProviderRegistry.from_settings(settings)
            _context = WorkflowContext(
                settings=settings,
                sessions=session_factory(),
                registry=registry,
                storage=S3Storage(settings),
                guard=BudgetGuard(session_factory(), retry_margin_pct=registry.retry_margin_pct),
            )
        return _context


def checkpointer() -> PostgresSaver:
    global _pool, _saver  # noqa: PLW0603
    with _lock:
        if _saver is None:
            _pool = create_checkpointer_pool(get_settings())
            _saver = PostgresSaver(_pool)
        return _saver


def _drop(*, close: bool) -> None:
    global _engine, _factory, _context, _pool, _saver
    if _engine is not None:
        _engine.dispose(close=close)
    if _pool is not None and close:
        _pool.close(timeout=5)
    _engine, _factory, _context, _pool, _saver = None, None, None, None, None


def reset_after_fork() -> None:
    """Drop inherited pool connections in a forked child (SQLAlchemy guidance).

    The checkpointer pool is only ever created inside task-executing child processes (the
    Celery parent never runs tasks), so a child never inherits one with live connections.
    """
    with _lock:
        _drop(close=False)


def shutdown() -> None:
    with _lock:
        _drop(close=True)
