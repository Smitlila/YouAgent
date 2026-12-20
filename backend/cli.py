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


def render_openapi(settings: Settings) -> str:
    """The API's OpenAPI document as stable, pretty JSON (the web contracts' source)."""
    import json  # noqa: PLC0415

    from youagent_api.main import create_app  # noqa: PLC0415 - imports the whole API

    # Building the schema needs no connections: they open in the app's lifespan only.
    document = create_app(settings).openapi()
    return json.dumps(document, indent=2, ensure_ascii=False) + "\n"


@app.command("openapi")
def openapi(
    output: Annotated[
        Path | None, typer.Option(help="Write to this file instead of standard output.")
    ] = None,
) -> None:
    """Export the OpenAPI document (used to generate packages/contracts)."""
    text = render_openapi(get_settings())
    if output is None:
        typer.echo(text, nl=False)
        return
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(text, encoding="utf-8")
    typer.echo(f"Wrote {output}.", err=True)


def _create_runs(
    factory: Any, settings: Settings, prompt: str, *, count: int | None = None
) -> tuple[str, list[uuid.UUID]]:
    """Parse the prompt into a brief for the owner's first channel and start its runs."""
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
        brief = parsed.to_brief(channel.id)
        if count is not None:
            brief = brief.model_copy(update={"count": count})
        created = create_brief(session, owner_id=owner.id, brief=brief)
        run_ids = [run.id for run in created.runs]
        commit_and_kick(
            session, factory, send_via_celery, max_attempts=settings.outbox_max_attempts
        )
    typer.echo(f"Brief {created.brief.id} on channel {channel.name!r}:")
    typer.echo(
        f"  count={brief.count} niche={parsed.niche} style={parsed.style} "
        f"target={parsed.target_seconds}s budget_limit_micro_usd="
        f"{parsed.budget_limit_micro_usd} deadline={parsed.deadline}"
    )
    typer.echo(f"  defaults used: {', '.join(parsed.defaults_used) or 'none'}")
    for run_id in run_ids:
        typer.echo(f"  run {run_id}")
    return channel.name, run_ids


@app.command("brief")
def brief(
    prompt: Annotated[str, typer.Argument(help='What to make, e.g. "Two science Shorts".')],
    wait: Annotated[bool, typer.Option(help="Follow progress until the runs stop.")] = True,
    timeout_s: Annotated[int, typer.Option(help="How long to follow progress.")] = 900,
) -> None:
    """Create a brief and its runs. Needs `make up` running."""
    settings = get_settings()
    engine = create_db_engine(settings)
    factory = create_session_factory(engine)
    try:
        _, run_ids = _create_runs(factory, settings, prompt)
        if wait:
            _follow_runs(factory, run_ids, timeout_s=timeout_s)
    except (ConflictError, ValidationFailedError) as exc:
        typer.echo(f"Error: {exc.message}", err=True)
        raise typer.Exit(code=1) from exc
    finally:
        engine.dispose()


DEMO_PROMPT = "One surprising science fact"
_DEMO_FILES = (
    ("final.mp4", "uri"),
    ("captions.srt", "captions_uri"),
    ("captions.vtt", "captions_vtt_uri"),
    ("contact-sheet.png", "contact_sheet_uri"),
    ("manifest.json", "manifest_uri"),
)


@app.command("demo")
def demo(
    prompt: Annotated[str, typer.Argument(help="What the Short is about.")] = DEMO_PROMPT,
    output: Annotated[Path, typer.Option(help="Where to save the files.")] = Path("demo-output"),
    timeout_s: Annotated[int, typer.Option(help="How long to wait for the render.")] = 900,
) -> None:
    """Make one mock-rendered Short end to end and save it locally. Needs `make up`.

    Uses the configured providers (mock by default: no credentials, no cost). Nothing is
    published: the run stops at `awaiting_publish_approval`.
    """
    settings = get_settings()
    engine = create_db_engine(settings)
    factory = create_session_factory(engine)
    try:
        _, run_ids = _create_runs(factory, settings, prompt, count=1)
        _follow_runs(factory, run_ids, timeout_s=timeout_s)
        folder = _save_demo(factory, settings, run_ids[0], output)
    except (ConflictError, ValidationFailedError) as exc:
        typer.echo(f"Error: {exc.message}", err=True)
        raise typer.Exit(code=1) from exc
    finally:
        engine.dispose()
    typer.echo(f"\nSaved to {folder}/ — open final.mp4 to watch it.")


def _save_demo(factory: Any, settings: Settings, run_id: uuid.UUID, output: Path) -> Path:
    import json  # noqa: PLC0415

    from backend.db.models import PublishMetadata, Render, WorkflowRun  # noqa: PLC0415
    from backend.providers.storage.s3 import S3Storage  # noqa: PLC0415
    from backend.workflows.calls import object_key  # noqa: PLC0415

    with factory() as session:
        run = session.get_one(WorkflowRun, run_id)
        if run.status != RunStatus.AWAITING_PUBLISH_APPROVAL.value or not run.current_render_id:
            typer.echo(
                f"Error: the run stopped at {run.status}"
                + (f" ({run.error_code}): {run.error_message}" if run.error_code else "."),
                err=True,
            )
            raise typer.Exit(code=1)
        final = session.get_one(Render, run.current_render_id)
        preview = session.scalar(
            select(Render).where(
                Render.run_id == run.id,
                Render.kind == "preview",
                Render.input_sha256 == final.input_sha256,
            )
        )
        metadata = session.get_one(PublishMetadata, run.current_metadata_id)
        storage = S3Storage(settings)
        folder = output / str(run.id)  # generated path: never derived from model output
        folder.mkdir(parents=True, exist_ok=True)
        for name, attribute in _DEMO_FILES:
            uri = getattr(final, attribute)
            if uri:
                storage.download_file(object_key(uri, storage.bucket), folder / name)
        if preview is not None and preview.uri:
            storage.download_file(object_key(preview.uri, storage.bucket), folder / "preview.mp4")
        (folder / "qa-report.json").write_text(json.dumps(final.qa_report, indent=2) + "\n")
        (folder / "metadata.json").write_text(json.dumps({
            "title": metadata.title, "description": metadata.description,
            "tags": metadata.tags, "language": metadata.language,
            "contains_synthetic_media": metadata.contains_synthetic_media,
            "sha256": metadata.sha256,
        }, indent=2, ensure_ascii=False) + "\n")  # fmt: skip
        _print_render_summary(final, metadata.title)
    return folder


def _print_render_summary(final: Any, title: str) -> None:
    probe = final.probe.get("final", {})
    video = probe.get("video") or {}
    audio = probe.get("audio") or {}
    loud = final.probe.get("loudness", {})
    report = final.qa_report
    typer.echo(f"\nTitle: {title}")
    typer.echo(
        f"Video: {video.get('codec_name')} {video.get('profile')} {video.get('pix_fmt')} "
        f"{video.get('width')}x{video.get('height')} {video.get('frame_rate')} fps, "
        f"{probe.get('duration_s', 0):.1f} s"
    )
    typer.echo(f"Audio: {audio.get('codec_name')} {audio.get('sample_rate')} Hz")
    typer.echo(
        f"Loudness: {loud.get('integrated_lufs')} LUFS integrated, "
        f"true peak {loud.get('true_peak_dbtp')} dBTP"
    )
    typer.echo(f"Quality review: {report.get('verdict', '?').upper()}")
    for check in report.get("checks", []):
        if check.get("status") in {"warn", "fail"}:
            typer.echo(f"  [{check['status']}] {check['message']}")
    typer.echo(f"  {report.get('disclaimer', '')}")
    if final.probe.get("mock_inputs"):
        typer.echo("This is a MOCK test render (badge burned in): not publishable content.")
    typer.echo("Nothing was published. The run is waiting for your approval.")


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
