"""Login rate limiting with Redis fixed-window counters (every attempt counts).

Fail-closed: if Redis is unreachable, login is refused (503) instead of
silently allowing unlimited guesses.
"""

from __future__ import annotations

import hashlib

import redis

from backend.core.errors import RateLimitedError, ServiceUnavailableError
from backend.core.logging import get_logger
from backend.core.settings import Settings

log = get_logger(__name__)


def _key(kind: str, value: str) -> str:
    digest = hashlib.sha256(value.strip().lower().encode()).hexdigest()[:32]
    return f"youagent:ratelimit:login:{kind}:{digest}"


class LoginRateLimiter:
    def __init__(self, client: redis.Redis, settings: Settings) -> None:
        self._redis = client
        self._window = settings.login_window_seconds
        self._limits = {
            "email": settings.login_max_attempts_per_email,
            "ip": settings.login_max_attempts_per_ip,
        }

    def _keys(self, email: str, ip: str) -> dict[str, str]:
        return {"email": _key("email", email), "ip": _key("ip", ip)}

    def hit(self, *, email: str, ip: str) -> None:
        """Count this login attempt, then refuse it if the email or IP is over its limit.

        Counting first, atomically (INCR in one MULTI/EXEC), closes the race in which
        concurrent guesses all read the same old count before any failure is recorded.
        """
        keys = self._keys(email, ip)
        try:
            pipe = self._redis.pipeline(transaction=True)
            for key in keys.values():
                pipe.incr(key)
                pipe.expire(key, self._window, nx=True)
                pipe.ttl(key)
            results = pipe.execute()
        except redis.RedisError as exc:
            log.exception("login_rate_limit_unavailable", error=type(exc).__name__)
            raise ServiceUnavailableError("Login is temporarily unavailable.") from exc
        for index, kind in enumerate(keys):
            count, ttl = int(results[index * 3]), results[index * 3 + 2]
            if count > self._limits[kind]:
                retry_after = int(ttl) if isinstance(ttl, int) and ttl > 0 else self._window
                raise RateLimitedError(
                    "Too many login attempts. Try again later.", retry_after_s=retry_after
                )

    def record_success(self, *, email: str) -> None:
        """A successful login clears the per-email counter (the IP counter keeps counting)."""
        try:
            self._redis.delete(_key("email", email))
        except redis.RedisError as exc:  # the login already succeeded; do not fail it
            log.warning("login_rate_limit_reset_failed", error=type(exc).__name__)
