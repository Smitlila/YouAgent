"""API behaviour that needs no infrastructure (middleware and error envelope)."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel
from youagent_api.errors import install_error_handlers
from youagent_api.middleware import MaxBodySizeMiddleware, RequestContextMiddleware

from backend.core.errors import ConflictError, RateLimitedError


class Payload(BaseModel):
    password: str
    count: int


def _app() -> FastAPI:
    app = FastAPI()
    install_error_handlers(app)
    app.add_middleware(MaxBodySizeMiddleware, max_bytes=64)
    app.add_middleware(RequestContextMiddleware)

    @app.post("/api/v1/echo")
    def echo(payload: Payload) -> dict[str, int]:
        return {"count": payload.count}

    @app.get("/api/v1/conflict")
    def conflict() -> None:
        raise ConflictError("Already exists.", details={"id": "x"})

    @app.get("/api/v1/limited")
    def limited() -> None:
        raise RateLimitedError("Slow down.", retry_after_s=30)

    @app.get("/api/v1/boom")
    def boom() -> None:
        raise RuntimeError("secret internals")

    @app.get("/plain")
    def plain() -> dict[str, str]:
        return {"ok": "yes"}

    return app


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(_app(), raise_server_exceptions=False) as test_client:
        yield test_client


def test_security_and_correlation_headers(client: TestClient) -> None:
    response = client.get("/api/v1/conflict", headers={"x-correlation-id": "client-abc-123"})
    assert response.headers["x-correlation-id"] == "client-abc-123"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert response.headers["cache-control"] == "no-store"
    assert "cache-control" not in client.get("/plain").headers


def test_domain_error_envelope(client: TestClient) -> None:
    response = client.get("/api/v1/conflict", headers={"x-correlation-id": "client-abc-123"})
    assert response.status_code == 409
    assert response.json() == {
        "error": {
            "code": "conflict",
            "message": "Already exists.",
            "details": {"id": "x"},
            "correlation_id": "client-abc-123",
        }
    }


def test_rate_limited_sets_retry_after(client: TestClient) -> None:
    response = client.get("/api/v1/limited")
    assert response.status_code == 429
    assert response.headers["retry-after"] == "30"


def test_validation_errors_never_echo_input(client: TestClient) -> None:
    response = client.post("/api/v1/echo", json={"password": "hunter2", "count": "many"})
    assert response.status_code == 422
    body = response.json()["error"]
    assert body["code"] == "validation_error"
    assert "hunter2" not in response.text
    assert "many" not in response.text
    assert body["details"]["errors"][0]["loc"] == ["body", "count"]


def test_unknown_route_and_method_use_envelope(client: TestClient) -> None:
    missing = client.get("/api/v1/nope")
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "not_found"
    wrong = client.delete("/api/v1/conflict")
    assert wrong.status_code == 405
    assert wrong.json()["error"]["code"] == "method_not_allowed"


def test_unhandled_error_is_500_with_correlation_and_no_internals(client: TestClient) -> None:
    response = client.get("/api/v1/boom", headers={"x-correlation-id": "client-abc-123"})
    assert response.status_code == 500
    assert response.headers["x-correlation-id"] == "client-abc-123"
    assert response.json()["error"] == {
        "code": "internal_error",
        "message": "An unexpected error occurred.",
        "details": {},
        "correlation_id": "client-abc-123",
    }
    assert "secret internals" not in response.text


def test_declared_oversized_body_is_413(client: TestClient) -> None:
    response = client.post(
        "/api/v1/echo",
        content=b"x" * 65,
        headers={"content-type": "application/json", "x-correlation-id": "client-abc-123"},
    )
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "payload_too_large"
    assert response.json()["error"]["correlation_id"] == "client-abc-123"


def test_streamed_oversized_body_is_413(client: TestClient) -> None:
    def chunks() -> Iterator[bytes]:
        for _ in range(4):
            yield b"x" * 32

    response = client.post(
        "/api/v1/echo", content=chunks(), headers={"content-type": "application/json"}
    )
    assert response.status_code == 413


def test_small_body_passes(client: TestClient) -> None:
    response = client.post("/api/v1/echo", json={"password": "p", "count": 2})
    assert response.status_code == 200
    assert response.json() == {"count": 2}
