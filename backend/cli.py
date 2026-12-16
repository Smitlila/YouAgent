"""`youagent` command-line interface (operational commands only)."""

from __future__ import annotations

import os
import secrets
import stat
import sys
import time
import uuid
from pathlib import Path
from typing import Annotated, Any

import typer
from pydantic import ValidationError
from sqlalchemy import select

from backend.core.errors import ConflictError, ValidationFailedError
from backend.core.settings import Settings, get_settings
from backend.db.session import create_db_engine, create_session_factory
from backend.domain.enums import RunStatus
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


@app.command("brief")
def brief(
    prompt: Annotated[str, typer.Argument(help='What to make, e.g. "Two science Shorts".')],
    wait: Annotated[bool, typer.Option(help="Follow progress until the runs stop.")] = True,
    timeout_s: Annotated[int, typer.Option(help="How long to follow progress.")] = 900,
) -> None:
    """Create a brief and its runs (the API arrives in M2b). Needs `make up` running."""
    from backend.agents.brief_parser import parse_brief  # noqa: PLC0415 - heavy imports
    from backend.agents.orchestrator import (  # noqa: PLC0415
        brief_defaults,
        create_brief,
        ensure_demo_channel,
    )
    from backend.core.clock import utcnow  # noqa: PLC0415
    from backend.db.models import ChannelProfile, User  # noqa: PLC0415
    from backend.workers.celery_app import send_via_celery  # noqa: PLC0415
    from backend.workers.outbox import commit_and_kick  # noqa: PLC0415

    settings = get_settings()
    engine = create_db_engine(settings)
    factory = create_session_factory(engine)
    try:
        with factory() as session:
            owner = session.scalar(select(User).where(User.role == "owner"))
            if owner is None:
                typer.echo("Error: create the owner account first (make create-owner).", err=True)
                raise typer.Exit(code=1)
            channel = ensure_demo_channel(session, owner.id, now=utcnow())
            profile = session.scalar(
                select(ChannelProfile).where(ChannelProfile.channel_id == channel.id)
            )
            parsed = parse_brief(prompt, defaults=brief_defaults(profile), now=utcnow())
            created = create_brief(session, owner_id=owner.id, brief=parsed.to_brief(channel.id))
            run_ids = [run.id for run in created.runs]
            commit_and_kick(
                session, factory, send_via_celery, max_attempts=settings.outbox_max_attempts
            )
    except (ConflictError, ValidationFailedError) as exc:
        typer.echo(f"Error: {exc.message}", err=True)
        engine.dispose()
        raise typer.Exit(code=1) from exc
    typer.echo(f"Brief {created.brief.id} on channel {channel.name!r}:")
    typer.echo(
        f"  count={parsed.count} niche={parsed.niche} style={parsed.style} "
        f"target={parsed.target_seconds}s budget_limit_micro_usd="
        f"{parsed.budget_limit_micro_usd} deadline={parsed.deadline}"
    )
    typer.echo(f"  defaults used: {', '.join(parsed.defaults_used) or 'none'}")
    for run_id in run_ids:
        typer.echo(f"  run {run_id}")
    try:
        if wait:
            _follow_runs(factory, run_ids, timeout_s=timeout_s)
    finally:
        engine.dispose()


def _follow_runs(factory: Any, run_ids: list[uuid.UUID], *, timeout_s: int) -> None:
    from backend.workflows.events import list_run_events  # noqa: PLC0415
    from backend.workflows.runs import get_run  # noqa: PLC0415
    from backend.workflows.state_machine import PROCESSING  # noqa: PLC0415

    cursors = dict.fromkeys(run_ids, 0)
    deadline = time.monotonic() + timeout_s
    active = set(run_ids)
    while active and time.monotonic() < deadline:
        with factory() as session:
            for run_id in run_ids:
                for event in list_run_events(session, run_id, after_seq=cursors[run_id]):
                    cursors[run_id] = event.seq
                    detail = " ".join(f"{k}={v}" for k, v in event.data.items())
                    typer.echo(f"[{str(run_id)[-8:]}] {event.type} {detail}")
                run = get_run(session, run_id)
                if RunStatus(run.status) not in PROCESSING and run_id in active:
                    active.discard(run_id)
                    typer.echo(
                        f"[{str(run_id)[-8:]}] now {run.status}"
                        + (f" ({run.error_code}): {run.error_message}" if run.error_code else "")
                    )
        if active:
            time.sleep(1)
    if active:
        typer.echo(f"Still running after {timeout_s}s; check again later.", err=True)


if __name__ == "__main__":  # pragma: no cover
    app()
