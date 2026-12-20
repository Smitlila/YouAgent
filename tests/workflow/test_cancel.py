"""A run canceled while a worker is inside a step never keeps a `running` attempt.

Found by the M3a browser tests: the queue showed a canceled run whose step was still
"running" minutes later. When the worker owning the step dies or hits an infrastructure
error after the cancel, its task is redelivered; the executor then sees a stopped run and
must close the orphaned attempt (it holds the run's lock, so no live worker owns it).
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.db.models import StepAttempt
from backend.domain.enums import StepStatus, WorkflowStep
from backend.workflows.context import WorkflowContext
from backend.workflows.events import list_run_events
from backend.workflows.executor import Outcome
from backend.workflows.runs import INTERRUPTED, start_attempt
from backend.workflows.service import cancel_run
from tests.integration.conftest import Owner
from tests.workflow.conftest import Channels, Runner


def test_redelivery_after_cancel_closes_the_orphaned_attempt(
    channels: Channels, db: Session, owner: Owner, ctx: WorkflowContext, runner: Runner
) -> None:
    run_id = channels.brief(channels.create())[0]
    # A worker opened the script step, then the owner canceled, then the worker died.
    attempt_id = start_attempt(db, run_id, WorkflowStep.SCRIPT).id
    db.commit()
    cancel_run(db, run_id, actor_id=owner.id)
    db.commit()

    assert runner.advance(ctx, run_id).outcome == Outcome.IDLE

    db.expire_all()
    attempt = db.get_one(StepAttempt, attempt_id)
    assert (attempt.status, attempt.error_kind) == (StepStatus.FAILED.value, INTERRUPTED)
    assert attempt.finished_at is not None
    assert attempt.error_message == "The run was canceled before this attempt finished."
    failed = [e for e in list_run_events(db, run_id) if e.type == "step.failed"]
    assert [(e.data["step"], e.data["error_kind"]) for e in failed] == [("script", INTERRUPTED)]

    # Another stray delivery changes nothing.
    assert runner.advance(ctx, run_id).outcome == Outcome.IDLE
    db.expire_all()
    running = db.scalars(
        select(StepAttempt).where(
            StepAttempt.run_id == run_id, StepAttempt.status == StepStatus.RUNNING.value
        )
    ).all()
    assert running == []
