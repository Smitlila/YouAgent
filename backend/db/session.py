"""Engine and session factory (synchronous SQLAlchemy everywhere, D-020)."""

from __future__ import annotations

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

from backend.core.settings import Settings


def create_db_engine(settings: Settings, *, statement_timeout_ms: int | None = None) -> Engine:
    """Engine with pool limits. `statement_timeout_ms=0` disables the timeout (migrations)."""
    timeout = (
        settings.db_statement_timeout_ms if statement_timeout_ms is None else statement_timeout_ms
    )
    return create_engine(
        settings.database_url,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_pre_ping=True,
        pool_recycle=1800,
        pool_timeout=10,
        connect_args={
            "connect_timeout": settings.db_connect_timeout_s,
            "application_name": "youagent",
            "options": f"-c statement_timeout={timeout} -c timezone=UTC",
        },
    )


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
