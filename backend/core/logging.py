"""Structured logging (structlog) with correlation IDs and secret redaction.

Standard-library loggers (uvicorn, celery, sqlalchemy) are routed through the
same processor chain so every line is JSON (or console in development) and
redacted.
"""

from __future__ import annotations

import logging
import logging.config
from typing import Any

import structlog
from structlog.typing import EventDict, WrappedLogger

from backend.security.redaction import REDACTED, is_sensitive_key, redact

_configured = False

# Celery logs "received", "succeeded" and "Sending due task" lines at INFO for every run of
# the 2-second outbox sweep (~130k lines/day). Only these heartbeat lines are dropped; sweep
# warnings/errors and every other task stay visible, and the sweep logs its own
# `outbox_sweep` event whenever it actually dispatches something.
_HEARTBEAT_TASK = "youagent.outbox.sweep"


class HeartbeatNoiseFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if record.levelno >= logging.WARNING or not record.name.startswith("celery."):
            return True
        return _HEARTBEAT_TASK not in record.getMessage()


def _redact_processor(_: WrappedLogger, __: str, event_dict: EventDict) -> EventDict:
    for key in list(event_dict.keys()):
        if key in {"timestamp", "level", "logger", "correlation_id"}:
            continue
        if is_sensitive_key(key):
            event_dict[key] = REDACTED
        else:
            event_dict[key] = redact(event_dict[key])
    return event_dict


def configure_logging(*, level: str = "INFO", json: bool = True, force: bool = False) -> None:
    """Idempotently configure structlog + stdlib logging for this process."""
    global _configured  # noqa: PLW0603 - process-wide one-time configuration
    if _configured and not force:
        return

    shared: list[Any] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
        _redact_processor,
    ]
    renderer: Any = (
        structlog.processors.JSONRenderer() if json else structlog.dev.ConsoleRenderer(colors=False)
    )

    structlog.configure(
        processors=[*shared, structlog.stdlib.ProcessorFormatter.wrap_for_formatter],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )

    logging.config.dictConfig(
        {
            "version": 1,
            "disable_existing_loggers": False,
            "formatters": {
                "structured": {
                    "()": structlog.stdlib.ProcessorFormatter,
                    "processors": [
                        structlog.stdlib.ProcessorFormatter.remove_processors_meta,
                        renderer,
                    ],
                    "foreign_pre_chain": shared,
                }
            },
            "filters": {"heartbeat": {"()": HeartbeatNoiseFilter}},
            "handlers": {
                "default": {
                    "class": "logging.StreamHandler",
                    "formatter": "structured",
                    "filters": ["heartbeat"],
                }
            },
            "root": {"handlers": ["default"], "level": level},
            "loggers": {
                "uvicorn": {"handlers": ["default"], "level": level, "propagate": False},
                "uvicorn.error": {"handlers": ["default"], "level": level, "propagate": False},
                # Request lines are logged by our own middleware with route templates.
                "uvicorn.access": {"handlers": [], "level": "WARNING", "propagate": False},
                "sqlalchemy.engine": {"level": "WARNING"},
                "botocore": {"level": "WARNING"},
                "urllib3": {"level": "WARNING"},
            },
        }
    )
    _configured = True


def get_logger(name: str | None = None) -> structlog.stdlib.BoundLogger:
    return structlog.stdlib.get_logger(name)
