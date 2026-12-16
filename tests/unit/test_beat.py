from __future__ import annotations

import os
import time
from pathlib import Path

import pytest
from celery.beat import PersistentScheduler

from backend.workers import beat


def test_every_tick_refreshes_the_heartbeat(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    heartbeat = tmp_path / "heartbeat"
    monkeypatch.setattr(beat, "HEARTBEAT_PATH", heartbeat)
    monkeypatch.setattr(PersistentScheduler, "tick", lambda self, *a, **k: 1.5)
    scheduler = object.__new__(beat.HeartbeatScheduler)  # no broker or schedule file needed

    assert scheduler.tick() == 1.5
    first = heartbeat.stat().st_mtime
    os.utime(heartbeat, (first - 100, first - 100))
    scheduler.tick()
    assert heartbeat.stat().st_mtime >= time.time() - 5


def test_heartbeat_failure_does_not_stop_scheduling(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(beat, "HEARTBEAT_PATH", tmp_path / "missing-dir" / "heartbeat")
    monkeypatch.setattr(PersistentScheduler, "tick", lambda self, *a, **k: 2.0)
    scheduler = object.__new__(beat.HeartbeatScheduler)
    assert scheduler.tick() == 2.0
