"""Backup and restore scripts against the running Compose Postgres."""

from __future__ import annotations

import os
import subprocess
import uuid
from pathlib import Path

import psycopg
import pytest
from sqlalchemy.orm import Session
from youagent_api.main import migration_head

from backend.core.settings import Settings
from backend.db.models import AuditEvent
from tests.integration.conftest import ROOT

pytestmark = pytest.mark.docker

RESTORE_DB = "youagent_restore_test"


def _run(
    script: str, *args: str, _cwd: str | None = None, **env: str
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(ROOT / "infra" / "scripts" / script), *args],
        capture_output=True,
        text=True,
        timeout=180,
        env={**os.environ, **env},
        cwd=_cwd,
        check=False,
    )


def _connect(settings: Settings, dbname: str) -> psycopg.Connection[tuple[object, ...]]:
    return psycopg.connect(
        host=settings.db_host,
        port=settings.db_port,
        user=settings.db_user,
        password=settings.db_password.get_secret_value(),
        dbname=dbname,
        connect_timeout=5,
        autocommit=True,
    )


def test_backup_and_restore_round_trip(db: Session, settings: Settings, tmp_path: Path) -> None:
    marker = f"backup-marker-{uuid.uuid4().hex}"
    db.add(AuditEvent(actor_type="system", action="test.backup", summary=marker))
    db.commit()

    # A relative BACKUP_DIR is resolved against the caller's directory.
    backup = _run(
        "backup.sh", SOURCE_DB=settings.db_name, BACKUP_DIR=tmp_path.name, _cwd=str(tmp_path.parent)
    )
    assert backup.returncode == 0, backup.stderr
    dump = Path(backup.stdout.strip())
    assert dump.is_absolute()
    assert dump.parent == tmp_path
    assert dump.is_file()
    assert dump.stat().st_mode & 0o077 == 0  # private
    assert not list(tmp_path.glob("*.partial"))

    try:
        # A path relative to the caller's directory (not the repo root) must work.
        relative = os.path.relpath(dump, tmp_path.parent)
        restore = _run("restore.sh", relative, TARGET_DB=RESTORE_DB, _cwd=str(tmp_path.parent))
        assert restore.returncode == 0, restore.stderr
        assert f"migration revision: {migration_head()}" in restore.stdout
        with _connect(settings, RESTORE_DB) as conn:
            found = conn.execute(
                "SELECT count(*) FROM audit_events WHERE summary = %s", (marker,)
            ).fetchone()
        assert found == (1,)
    finally:
        with _connect(settings, "postgres") as conn:
            conn.execute(f'DROP DATABASE IF EXISTS "{RESTORE_DB}" WITH (FORCE)')


def test_restore_refuses_the_main_database_without_force(settings: Settings) -> None:
    # The file does not exist, so even a broken guard could not touch any data.
    main_db = subprocess.run(
        ["docker", "compose", "exec", "-T", "postgres", "sh", "-c", 'printf %s "$POSTGRES_DB"'],
        capture_output=True,
        text=True,
        cwd=ROOT,
        timeout=60,
        check=True,
    ).stdout
    result = _run("restore.sh", "/nonexistent.dump", TARGET_DB=main_db)
    assert result.returncode == 2
    assert "refusing to overwrite the main database" in result.stderr


def test_restore_rejects_unsafe_database_names() -> None:
    result = _run("restore.sh", "/nonexistent.dump", TARGET_DB="x; DROP DATABASE y")
    assert result.returncode == 2
    assert "invalid database name" in result.stderr
