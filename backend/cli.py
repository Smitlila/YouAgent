"""`youagent` command-line interface (operational commands only)."""

from __future__ import annotations

import os
import secrets
import stat
import sys
from pathlib import Path
from typing import Annotated

import typer
from pydantic import ValidationError

from backend.core.errors import ConflictError, ValidationFailedError
from backend.core.settings import Settings, get_settings
from backend.db.session import create_db_engine, create_session_factory
from backend.security.auth import create_owner_account

app = typer.Typer(no_args_is_help=True, add_completion=False, help="YouAgent operations CLI.")

_GENERATED = {
    "POSTGRES_PASSWORD": lambda: secrets.token_urlsafe(24),
    "REDIS_PASSWORD": lambda: secrets.token_urlsafe(24),
    "GARAGE_RPC_SECRET": lambda: secrets.token_hex(32),
    "GARAGE_ADMIN_TOKEN": lambda: secrets.token_urlsafe(32),
    "GARAGE_METRICS_TOKEN": lambda: secrets.token_urlsafe(32),
    # Garage key format: "GK" + hex (Garage quick-start), secret 32 random bytes as hex.
    "YOUAGENT_S3_ACCESS_KEY_ID": lambda: "GK" + secrets.token_hex(16),
    "YOUAGENT_S3_SECRET_ACCESS_KEY": lambda: secrets.token_hex(32),
}


def render_env(template: str) -> str:
    """Replace every `change-me` placeholder we know how to generate."""
    lines: list[str] = []
    for line in template.splitlines():
        key, sep, value = line.partition("=")
        if sep and value.strip() == "change-me" and key.strip() in _GENERATED:
            lines.append(f"{key}={_GENERATED[key.strip()]()}")
        else:
            lines.append(line)
    return "\n".join(lines) + "\n"


@app.command("init-env")
def init_env(
    template: Annotated[Path, typer.Option(help="Template file.")] = Path(".env.example"),
    output: Annotated[Path, typer.Option(help="File to create.")] = Path(".env"),
) -> None:
    """Create .env from the template with freshly generated secrets. Never overwrites."""
    if output.exists():
        typer.echo(f"{output} already exists; refusing to overwrite it.", err=True)
        raise typer.Exit(code=1)
    content = render_env(template.read_text(encoding="utf-8"))
    fd = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, stat.S_IRUSR | stat.S_IWUSR)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(content)
    typer.echo(f"Created {output} (mode 600) with generated secrets.")


@app.command("create-owner")
def create_owner(
    email: Annotated[str, typer.Option(help="Owner login email.")],
    password_stdin: Annotated[
        bool, typer.Option("--password-stdin", help="Read the password from standard input.")
    ] = False,
    display_name: Annotated[str | None, typer.Option(help="Optional display name.")] = None,
) -> None:
    """Create the single owner account (refuses if an owner already exists)."""
    if password_stdin:
        password = sys.stdin.readline().rstrip("\n")
    else:
        password = typer.prompt("Password", hide_input=True, confirmation_prompt=True)

    engine = create_db_engine(get_settings())
    try:
        with create_session_factory(engine)() as session:
            user = create_owner_account(
                session, email=email, password=password, display_name=display_name
            )
            session.commit()
    except (ConflictError, ValidationFailedError) as exc:
        typer.echo(f"Error: {exc.message}", err=True)
        raise typer.Exit(code=1) from exc
    finally:
        engine.dispose()
    typer.echo(f"Owner account created for {user.email}.")


@app.command("check-config")
def check_config() -> None:
    """Validate configuration without printing any secret values."""
    try:
        settings = Settings()
    except ValidationError as exc:
        typer.echo("Configuration is invalid:", err=True)
        for error in exc.errors():
            loc = ".".join(str(p) for p in error["loc"]) or "(settings)"
            typer.echo(f"  - {loc}: {error['msg']}", err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(
        f"Configuration OK (environment={settings.environment}, live_mode={settings.live_mode})."
    )


if __name__ == "__main__":  # pragma: no cover
    app()
