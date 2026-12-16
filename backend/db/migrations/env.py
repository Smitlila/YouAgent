"""Alembic environment: uses YouAgent settings and the full model metadata."""

from __future__ import annotations

from alembic import context
from sqlalchemy import Connection

import backend.db.models  # noqa: F401 - registers every table on Base.metadata
from backend.core.settings import get_settings
from backend.db.base import Base
from backend.db.session import create_db_engine

target_metadata = Base.metadata


def _configure(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        compare_type=True,
        compare_server_default=True,
        transaction_per_migration=True,
    )


def run_migrations_offline() -> None:
    context.configure(
        url=get_settings().database_url.render_as_string(hide_password=True),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connection = context.config.attributes.get("connection")
    if connection is not None:  # supplied programmatically (tests)
        _configure(connection)
        with context.begin_transaction():
            context.run_migrations()
        return
    # DDL and backfills may legitimately run longer than the app's statement timeout.
    engine = create_db_engine(get_settings(), statement_timeout_ms=0)
    try:
        with engine.connect() as conn:
            _configure(conn)
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
