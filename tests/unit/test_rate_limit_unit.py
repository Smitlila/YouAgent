"""Fail-closed behaviour of the login limiter when Redis errors (no Redis needed)."""

from __future__ import annotations

from typing import Any

import pytest
import redis

from backend.core.errors import ServiceUnavailableError
from backend.security.rate_limit import LoginRateLimiter
from tests.conftest import make_settings


class BrokenRedis:
    def pipeline(self, transaction: bool = True) -> Any:
        raise redis.ConnectionError("down")

    def delete(self, *_: str) -> int:
        raise redis.ConnectionError("down")


def _limiter() -> LoginRateLimiter:
    return LoginRateLimiter(BrokenRedis(), make_settings())  # type: ignore[arg-type]


def test_hit_fails_closed() -> None:
    with pytest.raises(ServiceUnavailableError):
        _limiter().hit(email="a@example.com", ip="1.2.3.4")


def test_reset_after_successful_login_does_not_raise() -> None:
    _limiter().record_success(email="a@example.com")
