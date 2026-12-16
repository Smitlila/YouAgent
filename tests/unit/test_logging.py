from __future__ import annotations

import io
import json
import logging
from collections.abc import Iterator
from typing import Any

import pytest

from backend.core.correlation import bound_correlation_id
from backend.core.logging import HeartbeatNoiseFilter, configure_logging, get_logger


@pytest.fixture
def json_log() -> Iterator[io.StringIO]:
    """Configure JSON logging and capture the root handler's output in memory."""
    configure_logging(level="INFO", json=True, force=True)
    buffer = io.StringIO()
    handler = logging.getLogger().handlers[0]
    assert isinstance(handler, logging.StreamHandler)
    handler.setStream(buffer)
    yield buffer
    configure_logging(level="WARNING", json=False, force=True)


def _last_line(buffer: io.StringIO) -> dict[str, Any]:
    line: dict[str, Any] = json.loads(buffer.getvalue().strip().splitlines()[-1])
    return line


def test_json_logs_carry_correlation_id_and_redact_secrets(json_log: io.StringIO) -> None:
    with bound_correlation_id("corr-12345678"):
        get_logger("test").info(
            "provider_called",
            api_key="sk-ant-api03-supersecretvalue",
            detail="Authorization: Bearer abcdefghijklmnop",
            input_tokens=321,
        )
    line = _last_line(json_log)
    assert line["event"] == "provider_called"
    assert line["correlation_id"] == "corr-12345678"
    assert line["level"] == "info"
    assert line["api_key"] == "[REDACTED]"
    assert "abcdefghijklmnop" not in line["detail"]
    assert line["input_tokens"] == 321


def test_stdlib_loggers_are_routed_and_redacted(json_log: io.StringIO) -> None:
    logging.getLogger("third.party").warning("connecting to redis://:hunter2@redis:6379/0")
    line = _last_line(json_log)
    assert line["logger"] == "third.party"
    assert "hunter2" not in line["event"]


def test_configure_logging_is_idempotent_without_force() -> None:
    configure_logging(level="WARNING", json=False, force=True)
    root_handlers = list(logging.getLogger().handlers)
    configure_logging(level="DEBUG", json=True)
    assert logging.getLogger().handlers == root_handlers
    assert logging.getLogger().level == logging.WARNING


def _record(name: str, level: int, message: str) -> logging.LogRecord:
    return logging.LogRecord(name, level, __file__, 1, message, (), None)


def test_heartbeat_filter_drops_only_routine_sweep_lines() -> None:
    noise = HeartbeatNoiseFilter()
    sweep = "Task youagent.outbox.sweep[abc] succeeded in 0.01s: 0"
    assert not noise.filter(_record("celery.app.trace", logging.INFO, sweep))
    beat_line = "Scheduler: Sending due task outbox-sweep (youagent.outbox.sweep)"
    assert not noise.filter(_record("celery.beat", logging.INFO, beat_line))
    assert noise.filter(_record("celery.app.trace", logging.ERROR, sweep))  # failures stay
    other = "Task youagent.maintenance.ping[abc] succeeded in 0.01s: True"
    assert noise.filter(_record("celery.app.trace", logging.INFO, other))
    assert noise.filter(_record("backend.workers.tasks", logging.INFO, sweep))
