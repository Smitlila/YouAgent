"""Correlation IDs propagated API -> outbox -> background task -> logs."""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

import structlog

_CORRELATION_ID: ContextVar[str | None] = ContextVar("correlation_id", default=None)
_VALID = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


def new_correlation_id() -> str:
    return uuid.uuid4().hex


def sanitize_correlation_id(raw: str | None) -> str:
    """Accept a caller-supplied ID only if it is short and harmless; otherwise mint one."""
    if raw and _VALID.fullmatch(raw):
        return raw
    return new_correlation_id()


def get_correlation_id() -> str | None:
    return _CORRELATION_ID.get()


def bind_correlation_id(value: str) -> None:
    _CORRELATION_ID.set(value)
    structlog.contextvars.bind_contextvars(correlation_id=value)


def clear_correlation_id() -> None:
    _CORRELATION_ID.set(None)
    structlog.contextvars.unbind_contextvars("correlation_id")


@contextmanager
def bound_correlation_id(value: str | None) -> Iterator[str]:
    """Bind a (sanitized) correlation ID for the duration of a block, then restore."""
    previous = _CORRELATION_ID.get()
    current = sanitize_correlation_id(value)
    bind_correlation_id(current)
    try:
        yield current
    finally:
        if previous is None:
            clear_correlation_id()
        else:
            bind_correlation_id(previous)
