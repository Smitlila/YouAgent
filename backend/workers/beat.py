"""Celery beat scheduler with a liveness heartbeat for the container healthcheck (D-026).

Celery's PersistentScheduler does not rewrite its schedule file on a fixed cadence, so the
file's age says nothing about liveness. This scheduler touches a heartbeat file after every
scheduler tick (at least every few seconds with the 2-second outbox sweep); a stuck or dead
loop stops updating it and the healthcheck fails.
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

from celery.beat import PersistentScheduler

from backend.core.logging import get_logger

HEARTBEAT_PATH = Path(tempfile.gettempdir()) / "youagent-beat-heartbeat"

log = get_logger(__name__)


class HeartbeatScheduler(PersistentScheduler):
    def tick(self, *args: Any, **kwargs: Any) -> float:
        interval: float = super().tick(*args, **kwargs)
        try:
            HEARTBEAT_PATH.touch(exist_ok=True)
        except OSError as exc:  # the healthcheck will report it; scheduling continues
            log.warning("beat_heartbeat_failed", error=type(exc).__name__)
        return interval
