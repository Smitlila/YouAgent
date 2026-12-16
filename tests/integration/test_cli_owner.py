from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from backend.cli import app
from backend.db.models import AuditEvent, User
from backend.security.passwords import verify_password

runner = CliRunner()


def test_create_owner_from_stdin(db: Session) -> None:
    result = runner.invoke(
        app,
        ["create-owner", "--email", "Me@Example.com", "--password-stdin", "--display-name", "Me"],
        input="a-very-good-password\n",
    )
    assert result.exit_code == 0, result.output
    assert "Owner account created for me@example.com." in result.output
    assert "a-very-good-password" not in result.output
    user = db.scalars(select(User)).one()
    assert user.role == "owner"
    assert user.display_name == "Me"
    assert verify_password(user.password_hash, "a-very-good-password")
    assert db.scalars(select(AuditEvent.action)).all() == ["owner.created"]

    again = runner.invoke(
        app,
        ["create-owner", "--email", "other@example.com", "--password-stdin"],
        input="another-good-password\n",
    )
    assert again.exit_code == 1
    assert "An owner account already exists." in again.output


def test_create_owner_rejects_weak_password(db: Session) -> None:
    result = runner.invoke(
        app, ["create-owner", "--email", "me@example.com", "--password-stdin"], input="short\n"
    )
    assert result.exit_code == 1
    assert "at least 12 characters" in result.output
    assert db.scalars(select(User)).all() == []
