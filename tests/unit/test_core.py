from __future__ import annotations

import uuid
from datetime import UTC

import pytest
import structlog

from backend.core import correlation
from backend.core.clock import utcnow
from backend.core.errors import (
    HTTP_STATUS,
    ConflictError,
    ErrorCode,
    ForbiddenError,
    NotFoundError,
    RateLimitedError,
    ServiceUnavailableError,
    UnauthenticatedError,
    ValidationFailedError,
    YouAgentError,
)
from backend.core.ids import new_id


def test_new_id_is_time_ordered_uuid7() -> None:
    ids = [new_id() for _ in range(200)]
    assert all(isinstance(i, uuid.UUID) and i.version == 7 for i in ids)
    assert ids == sorted(ids)
    assert len(set(ids)) == len(ids)


def test_utcnow_is_aware_utc() -> None:
    now = utcnow()
    assert now.tzinfo is UTC


def test_every_error_code_has_an_http_status() -> None:
    assert set(HTTP_STATUS) == set(ErrorCode)


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (ValidationFailedError("x"), 422),
        (UnauthenticatedError("x"), 401),
        (ForbiddenError("x"), 403),
        (NotFoundError("x"), 404),
        (ConflictError("x"), 409),
        (RateLimitedError("x", retry_after_s=7), 429),
        (ServiceUnavailableError("x"), 503),
        (YouAgentError("x"), 500),
    ],
)
def test_error_statuses(error: YouAgentError, status: int) -> None:
    assert error.http_status == status
    assert error.message == "x"


def test_rate_limited_error_carries_retry_after() -> None:
    error = RateLimitedError("slow down", retry_after_s=42)
    assert error.retry_after_s == 42
    assert error.details == {"retry_after_s": 42}


@pytest.mark.parametrize(
    ("raw", "accepted"),
    [
        ("abcd1234", True),
        ("A" * 64, True),
        ("short", False),
        ("A" * 65, False),
        ("has space 123", False),
        ("x\nInjected: header", False),
        (None, False),
    ],
)
def test_sanitize_correlation_id(raw: str | None, accepted: bool) -> None:
    result = correlation.sanitize_correlation_id(raw)
    assert (result == raw) is accepted
    assert len(result) >= 8


def test_bound_correlation_id_restores_previous_value() -> None:
    correlation.clear_correlation_id()
    with correlation.bound_correlation_id("outer-12345") as outer:
        assert correlation.get_correlation_id() == outer == "outer-12345"
        with correlation.bound_correlation_id(None) as inner:
            assert correlation.get_correlation_id() == inner != outer
            assert structlog.contextvars.get_contextvars()["correlation_id"] == inner
        assert correlation.get_correlation_id() == "outer-12345"
    assert correlation.get_correlation_id() is None
    assert "correlation_id" not in structlog.contextvars.get_contextvars()
