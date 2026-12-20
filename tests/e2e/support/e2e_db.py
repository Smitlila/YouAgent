"""Throwaway-database helper for the Playwright suite (never the owner's database).

    uv run python tests/e2e/support/e2e_db.py reset   # between specs: wait idle, purge, truncate
    uv run python tests/e2e/support/e2e_db.py purge   # at the end: delete the run's stored files

`POSTGRES_DB` must name the throwaway database (it must end in `_e2e`); anything else is
refused, so a mistake can never empty the real database. Media objects are deleted by the
exact URIs recorded in `assets` and `renders`, never by prefix.
"""

from __future__ import annotations

import sys
import time

from sqlalchemy import Engine, text

from backend.core.settings import Settings
from backend.db.session import create_db_engine
from backend.providers.storage.s3 import S3Storage
from backend.workflows.calls import object_key

PROCESSING = (
    "queued",
    "researching",
    "scripting",
    "storyboarding",
    "generating",
    "rendering",
    "quality_review",
)
URI_QUERY = """
    SELECT uri FROM assets WHERE uri IS NOT NULL
    UNION SELECT uri FROM renders WHERE uri IS NOT NULL
    UNION SELECT manifest_uri FROM renders WHERE manifest_uri IS NOT NULL
    UNION SELECT captions_uri FROM renders WHERE captions_uri IS NOT NULL
    UNION SELECT captions_vtt_uri FROM renders WHERE captions_vtt_uri IS NOT NULL
    UNION SELECT contact_sheet_uri FROM renders WHERE contact_sheet_uri IS NOT NULL
"""
KEEP_TABLES = {"alembic_version", "users"}


def _settings() -> Settings:
    settings = Settings()
    if not settings.db_name.endswith("_e2e"):
        raise SystemExit(f"Refusing: POSTGRES_DB={settings.db_name!r} is not a *_e2e database.")
    return settings


def _wait_idle(engine: Engine, timeout_s: float = 120.0) -> None:
    deadline = time.monotonic() + timeout_s
    while True:
        with engine.connect() as conn:
            # A canceled run's worker may still be finishing its current step: wait for that
            # too, or its late writes would land after the reset (and leave orphan objects).
            busy = conn.execute(
                text(
                    "SELECT (SELECT count(*) FROM workflow_runs WHERE status = ANY(:s))"
                    " + (SELECT count(*) FROM step_attempts WHERE status = 'running')"
                ),
                {"s": list(PROCESSING)},
            ).scalar_one()
        if busy == 0:
            return
        if time.monotonic() > deadline:
            raise SystemExit(f"Runs or steps still active after {timeout_s:.0f}s; not resetting.")
        time.sleep(2)


def purge(settings: Settings) -> int:
    engine = create_db_engine(settings)
    storage = S3Storage(settings)
    with engine.connect() as conn:
        uris = [row[0] for row in conn.execute(text(URI_QUERY))]
    for uri in uris:
        storage.delete(object_key(uri, storage.bucket))
    engine.dispose()
    return len(uris)


def reset(settings: Settings) -> None:
    engine = create_db_engine(settings)
    _wait_idle(engine)
    deleted = purge(settings)
    with engine.begin() as conn:
        tables = [
            row[0]
            for row in conn.execute(
                text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
            )
            if row[0] not in KEEP_TABLES
        ]
        quoted = ", ".join(f'"{name}"' for name in sorted(tables))
        conn.execute(text(f"TRUNCATE {quoted} RESTART IDENTITY CASCADE"))
    engine.dispose()
    sys.stdout.write(
        f"reset {settings.db_name}: {len(tables)} tables emptied, {deleted} objects deleted\n"
    )


def main(argv: list[str]) -> None:
    if len(argv) != 2 or argv[1] not in {"reset", "purge"}:
        raise SystemExit("usage: e2e_db.py reset|purge")
    settings = _settings()
    if argv[1] == "reset":
        reset(settings)
    else:
        sys.stdout.write(f"purged {purge(settings)} objects from {settings.db_name}\n")


if __name__ == "__main__":
    main(sys.argv)
