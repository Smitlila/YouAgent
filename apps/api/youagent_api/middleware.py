"""Pure-ASGI middleware (safe for streaming responses such as SSE)."""

from __future__ import annotations

import json
import time
from typing import Any

import structlog
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from backend.core.correlation import (
    bind_correlation_id,
    clear_correlation_id,
    get_correlation_id,
    sanitize_correlation_id,
)
from backend.core.errors import ErrorCode
from backend.core.logging import get_logger
from backend.core.metrics import HTTP_LATENCY, HTTP_REQUESTS

log = get_logger("youagent.http")

CORRELATION_HEADER = b"x-correlation-id"

_SECURITY_HEADERS: tuple[tuple[bytes, bytes], ...] = (
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"no-referrer"),
    (b"cross-origin-opener-policy", b"same-origin"),
    (b"permissions-policy", b"camera=(), microphone=(), geolocation=()"),
)


def _header(scope: Scope, name: bytes) -> str | None:
    for key, value in scope.get("headers", []):
        if key == name:
            return str(value.decode("latin-1"))
    return None


class RequestContextMiddleware:
    """Correlation ID, security headers, access log and Prometheus metrics."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        correlation_id = sanitize_correlation_id(_header(scope, CORRELATION_HEADER))
        structlog.contextvars.clear_contextvars()
        bind_correlation_id(correlation_id)
        started = time.perf_counter()
        status_holder: dict[str, int] = {"status": 500}
        response_started = False

        async def send_wrapper(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
                status_holder["status"] = message["status"]
                headers = list(message.get("headers", []))
                headers.append((CORRELATION_HEADER, correlation_id.encode()))
                headers.extend(_SECURITY_HEADERS)
                if scope["path"].startswith("/api/"):
                    headers.append((b"cache-control", b"no-store"))
                message["headers"] = headers
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        except Exception as exc:
            # Handled here (not by Starlette's outermost handler) so the 500 response
            # still carries the correlation ID and security headers.
            log.exception("unhandled_error", error=type(exc).__name__)
            if response_started:
                raise
            await _send_json(
                send_wrapper, 500, ErrorCode.INTERNAL_ERROR, "An unexpected error occurred."
            )
        finally:
            elapsed = time.perf_counter() - started
            route = scope.get("route")
            template = getattr(route, "path", None) or "unmatched"
            method = scope["method"]
            status = status_holder["status"]
            user_id = scope.get("state", {}).get("user_id")
            HTTP_REQUESTS.labels(method=method, route=template, status=str(status)).inc()
            HTTP_LATENCY.labels(method=method, route=template).observe(elapsed)
            log.info(
                "http_request",
                method=method,
                route=template,
                status=status,
                duration_ms=round(elapsed * 1000, 2),
                **({"user_id": user_id} if user_id else {}),
            )
            clear_correlation_id()
            structlog.contextvars.clear_contextvars()


class MaxBodySizeMiddleware:
    """Reject request bodies larger than `max_bytes` with 413 (declared or streamed)."""

    def __init__(self, app: ASGIApp, *, max_bytes: int) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        declared = _header(scope, b"content-length")
        if declared is not None and declared.isdigit() and int(declared) > self.max_bytes:
            await _send_payload_too_large(send)
            return

        received = 0
        response_started = False
        rejected = False

        async def limited_receive() -> Message:
            # Streamed bodies: answer 413 ourselves, then tell the app the client went
            # away. (Raising here would be turned into a generic 400 by body parsing.)
            nonlocal received, rejected
            if rejected:
                return {"type": "http.disconnect"}
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_bytes:
                    rejected = True
                    if not response_started:
                        await _send_payload_too_large(send)
                    return {"type": "http.disconnect"}
            return message

        async def guarded_send(message: Message) -> None:
            nonlocal response_started
            if rejected:
                return  # the 413 has already been sent; drop the app's own reply
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, guarded_send)
        except Exception as exc:
            if not rejected:
                raise
            # Expected: the app saw the synthetic disconnect after the 413 was sent.
            log.info("request_body_rejected_app_error", error=type(exc).__name__)


async def _send_payload_too_large(send: Send) -> None:
    await _send_json(send, 413, ErrorCode.PAYLOAD_TOO_LARGE, "Request body is too large.")


async def _send_json(send: Send, status: int, code: ErrorCode, message: str) -> None:
    body: dict[str, Any] = {
        "error": {
            "code": code.value,
            "message": message,
            "details": {},
            "correlation_id": get_correlation_id(),
        }
    }
    payload = json.dumps(body).encode()
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(payload)).encode()),
            ],
        }
    )
    await send({"type": "http.response.body", "body": payload})
