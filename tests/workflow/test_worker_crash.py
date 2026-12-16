"""M2a acceptance: kill the worker during `generating`, restart it, and the run completes.

Real Celery worker processes (prefork, both queues), real Redis, PostgreSQL and Garage.
The mock image provider is slowed down so the kill lands in the middle of `visuals`.
The first worker's whole process group gets SIGKILL: no clean shutdown, no task ack, no
lock release. Its Postgres connections die with it, which frees the run's execution lock.
A second worker starts, and the beat-scheduled `workflow.recover` task (sent here
directly) re-starts the run, which resumes from its last checkpoint.

Asserts: the run finishes; completed steps were not executed again; the interrupted step
has exactly one `interrupted` attempt and one successful one; no asset was created twice;
assets made before the kill are untouched.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import IO

import pytest
import yaml
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from backend.db.models import Asset, Scene, StepAttempt, WorkflowRun
from backend.domain.enums import AssetKind, AssetStatus, RunStatus, RunStopReason, StepStatus
from backend.workers.celery_app import app, send_via_celery
from backend.workers.outbox import commit_and_kick
from tests.integration.conftest import ROOT
from tests.workflow.conftest import Channels, load_config

IMAGE_LATENCY_MS = 700


class Worker:
    def __init__(self, name: str, env: dict[str, str], log: IO[bytes]) -> None:
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "celery", "--app=backend.workers.celery_app:app", "worker",
             "--queues=default,media", "--concurrency=1", "--pool=prefork",
             "--without-gossip", "--without-mingle", "--without-heartbeat",
             "--loglevel=WARNING", f"--hostname={name}@%h"],
            cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT,
            start_new_session=True, shell=False,
        )  # fmt: skip

    def kill(self) -> None:
        if self.proc.poll() is None:
            os.killpg(self.proc.pid, signal.SIGKILL)
        self.proc.wait(timeout=30)

    def stop(self) -> None:
        if self.proc.poll() is None:
            os.killpg(self.proc.pid, signal.SIGTERM)
            try:
                self.proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                self.kill()


@pytest.fixture
def start_worker(tmp_path: Path) -> Iterator[Callable[[str], Worker]]:
    config = load_config(mock_image={"options": {"latency_ms": IMAGE_LATENCY_MS}})
    config_path = tmp_path / "providers.yaml"
    config_path.write_text(yaml.safe_dump(config))
    env = {
        **os.environ,  # already points at the test database and Redis DB (tests/conftest.py)
        "PYTHONPATH": f"{ROOT}{os.pathsep}{ROOT / 'apps' / 'api'}",
        "YOUAGENT_PROVIDERS_CONFIG_PATH": str(config_path),
        "YOUAGENT_SCRATCH_DIR": str(tmp_path / "scratch"),
        "YOUAGENT_WORKFLOW_STALL_AFTER_S": "5",
        "LANGSMITH_TRACING": "false",
    }
    workers: list[Worker] = []
    logs: list[IO[bytes]] = []

    def start(name: str) -> Worker:
        log = (tmp_path / f"{name}.log").open("wb")
        logs.append(log)
        worker = Worker(name, env, log)
        workers.append(worker)
        return worker

    yield start
    for worker in workers:
        worker.stop()
    for log in logs:
        log.close()


def wait_for(predicate: Callable[[], bool], timeout_s: float, what: str) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.1)
    raise AssertionError(f"timed out waiting for {what}")


TERMINAL_OR_STOPPED = {s.value for s in (RunStatus.FAILED, RunStatus.CANCELED, RunStatus.BLOCKED)}


def ready_images(db: Session, run_id: uuid.UUID) -> list[Asset]:
    db.expire_all()
    return list(db.scalars(select(Asset).where(
        Asset.run_id == run_id, Asset.kind == AssetKind.IMAGE.value,
        Asset.status == AssetStatus.READY.value)))  # fmt: skip


@pytest.mark.timeout(400)  # real workers + recovery sweep; the waits below fail first
def test_killed_worker_mid_generation_resumes_without_redoing_work(
    start_worker: Callable[[str], Worker],
    channels: Channels,
    db: Session,
    session_factory: sessionmaker[Session],
) -> None:
    run_id = channels.brief(channels.create())[0]
    first = start_worker("first")
    commit_and_kick(db, session_factory, send_via_celery)

    def first_images_ready() -> bool:
        if len(ready_images(db, run_id)) >= 2:
            return True
        run = db.get_one(WorkflowRun, run_id)
        if run.status in TERMINAL_OR_STOPPED:
            raise AssertionError(f"run stopped before the crash: {run.status} ({run.error_code})")
        return False

    wait_for(first_images_ready, 90, "the first images")
    first.kill()
    assert first.proc.returncode == -signal.SIGKILL

    db.expire_all()
    run = db.get_one(WorkflowRun, run_id)
    assert run.status == RunStatus.GENERATING.value
    scenes = (
        db.scalar(
            select(func.count())
            .select_from(Scene)
            .where(Scene.storyboard_id == run.current_storyboard_id)
        )
        or 0
    )
    before = {
        a.id: (a.idempotency_key, a.sha256, a.uri, a.updated_at)
        for a in db.scalars(
            select(Asset).where(Asset.run_id == run_id, Asset.status == AssetStatus.READY.value)
        )
    }
    assert len([1 for a in ready_images(db, run_id)]) < scenes, "killed too late to prove much"
    db.rollback()

    start_worker("second")

    # Beat would send this every `workflow_recover_interval_s`; the stall threshold is 5 s.
    def recovered() -> bool:
        app.send_task("youagent.workflow.recover", queue="default")
        db.expire_all()
        attempts = db.scalars(
            select(StepAttempt).where(StepAttempt.run_id == run_id, StepAttempt.step == "visuals")
        ).all()
        return len(attempts) >= 2

    wait_for(recovered, 90, "the recovery sweep to restart the run")

    def finished() -> bool:
        db.expire_all()
        return db.get_one(WorkflowRun, run_id).status != RunStatus.GENERATING.value

    wait_for(finished, 180, "the run to finish generating")

    db.expire_all()
    run = db.get_one(WorkflowRun, run_id)
    assert (run.status, run.error_code) == (
        RunStatus.BLOCKED.value,
        RunStopReason.STAGE_UNAVAILABLE.value,
    )

    attempts = db.scalars(
        select(StepAttempt).where(StepAttempt.run_id == run_id).order_by(StepAttempt.started_at)
    ).all()
    by_step: dict[str, list[StepAttempt]] = {}
    for attempt in attempts:
        by_step.setdefault(attempt.step, []).append(attempt)
    for step in ("research", "script", "storyboard", "spend_gate", "narrate", "retime"):
        assert [a.status for a in by_step[step]] == [StepStatus.SUCCEEDED.value], step
    visuals = by_step["visuals"]
    assert [(a.attempt, a.status, a.error_kind) for a in visuals] == [
        (1, StepStatus.FAILED.value, "interrupted"),
        (2, StepStatus.SUCCEEDED.value, None),
    ]

    assets = db.scalars(select(Asset).where(Asset.run_id == run_id)).all()
    keys = [a.idempotency_key for a in assets]
    assert len(keys) == len(set(keys)), "an asset was created twice"
    kinds = [a.kind for a in assets]
    assert kinds.count(AssetKind.IMAGE.value) == scenes
    assert kinds.count(AssetKind.NARRATION.value) == 1
    assert all(a.status == AssetStatus.READY.value for a in assets)
    after = {a.id: (a.idempotency_key, a.sha256, a.uri, a.updated_at) for a in assets}
    for asset_id, snapshot in before.items():
        assert after[asset_id] == snapshot, "an asset made before the crash was redone"
