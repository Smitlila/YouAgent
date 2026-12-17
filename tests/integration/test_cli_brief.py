"""`youagent brief`: create a brief from plain language (also available as POST /briefs)."""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from backend.cli import app
from backend.db.models import Brief, ChannelProfile, OutboxEvent, WorkflowRun
from backend.domain.enums import OutboxStatus
from tests.integration.conftest import Owner

runner = CliRunner()
SPEC_EXAMPLE = ("Create two original science Shorts for tomorrow, using a cinematic style "
                "and a $5 total cap.")  # fmt: skip


def test_brief_creates_runs_and_dispatches_them(db: Session, owner: Owner) -> None:
    result = runner.invoke(app, ["brief", SPEC_EXAMPLE, "--no-wait"])
    assert result.exit_code == 0, result.output
    assert "count=2 niche=science style=cinematic" in result.output
    assert "budget_limit_micro_usd=5000000" in result.output
    brief = db.scalars(select(Brief)).one()
    assert brief.count == 2
    assert brief.budget_limit_micro_usd == 5_000_000
    runs = db.scalars(select(WorkflowRun).where(WorkflowRun.brief_id == brief.id)).all()
    assert len(runs) == 2
    assert all(str(r.id) in result.output for r in runs)
    events = db.scalars(select(OutboxEvent).where(OutboxEvent.topic == "workflow.advance")).all()
    assert {e.status for e in events} == {OutboxStatus.DISPATCHED.value}


def test_brief_follows_progress_until_its_timeout(db: Session, owner: Owner) -> None:
    result = runner.invoke(app, ["brief", "A short about bees", "--timeout-s", "1"])
    assert result.exit_code == 0, result.output
    assert "run.created" in result.output  # no worker here, so the run stays queued
    assert "Still running after 1s" in result.output


def test_brief_needs_an_owner(db: Session) -> None:
    result = runner.invoke(app, ["brief", SPEC_EXAMPLE, "--no-wait"])
    assert result.exit_code == 1
    assert "create the owner account first" in result.output
    assert db.scalar(select(func.count()).select_from(Brief)) == 0


def test_brief_reports_invalid_requests(db: Session, owner: Owner) -> None:
    result = runner.invoke(app, ["brief", "Make 40 shorts", "--no-wait"])
    assert result.exit_code == 1
    assert "between 1 and 10" in result.output

    runner.invoke(app, ["brief", "A short about bees", "--no-wait"])  # creates the channel
    profile = db.scalars(select(ChannelProfile)).one()
    profile.prohibited_topics = ["bees"]
    db.commit()
    result = runner.invoke(app, ["brief", "Another short about bees", "--no-wait"])
    assert result.exit_code == 1
    assert "prohibits" in result.output


def test_demo_reports_a_run_that_did_not_finish(db: Session, owner: Owner) -> None:
    result = runner.invoke(app, ["demo", "--timeout-s", "1"])
    assert result.exit_code == 1
    assert "the run stopped at queued" in result.output
    brief = db.scalars(select(Brief)).one()
    assert brief.count == 1
