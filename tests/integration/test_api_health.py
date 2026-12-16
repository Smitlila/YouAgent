from __future__ import annotations

import dataclasses
import socket
import time

from fastapi.testclient import TestClient
from youagent_api.main import migration_head

from tests.integration.conftest import ClientFactory, closed_port


def test_health(client: TestClient) -> None:
    response = client.get("/api/v1/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "service": "youagent-api", "version": "0.1.0"}


def test_ready_when_all_dependencies_are_up(client: TestClient) -> None:
    response = client.get("/api/v1/ready")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "ready"
    assert set(body["checks"]) == {"database", "migrations", "redis", "storage"}
    assert all(check["ok"] for check in body["checks"].values())


def test_ready_reports_unreachable_redis(make_client: ClientFactory) -> None:
    client = make_client(redis_port=closed_port(), redis_timeout_s=1.0)
    response = client.get("/api/v1/ready")
    assert response.status_code == 503
    checks = response.json()["checks"]
    assert checks["redis"] == {"ok": False, "detail": "unreachable"}
    assert checks["database"]["ok"] is True
    assert checks["storage"]["ok"] is True


def test_ready_reports_unreachable_database(make_client: ClientFactory) -> None:
    client = make_client(db_port=closed_port(), db_connect_timeout_s=1)
    response = client.get("/api/v1/ready")
    assert response.status_code == 503
    checks = response.json()["checks"]
    assert checks["database"] == {"ok": False, "detail": "unreachable"}
    assert checks["migrations"]["ok"] is False


def test_ready_reports_unreachable_storage(make_client: ClientFactory) -> None:
    client = make_client(s3_endpoint_url=f"http://127.0.0.1:{closed_port()}")
    response = client.get("/api/v1/ready")
    assert response.status_code == 503
    assert response.json()["checks"]["storage"] == {"ok": False, "detail": "unreachable"}


def test_ready_reports_pending_migrations(client: TestClient) -> None:
    state = client.app.state.youagent  # type: ignore[attr-defined]
    client.app.state.youagent = dataclasses.replace(state, migration_head="9999")  # type: ignore[attr-defined]
    response = client.get("/api/v1/ready")
    assert response.status_code == 503
    expected = f"at {migration_head()}, expected 9999"
    assert response.json()["checks"]["migrations"]["detail"] == expected


def test_metrics_use_route_templates(client: TestClient) -> None:
    client.get("/api/v1/health")
    client.get("/api/v1/does-not-exist")
    metrics = client.get("/metrics")
    assert metrics.status_code == 200
    text = metrics.text
    assert 'youagent_http_requests_total{method="GET",route="/api/v1/health",status="200"}' in text
    assert 'route="unmatched",status="404"' in text
    assert "/api/v1/does-not-exist" not in text


def test_openapi_documents_the_api(client: TestClient) -> None:
    spec = client.get("/api/v1/openapi.json").json()
    assert spec["info"]["title"] == "YouAgent API"
    assert set(spec["paths"]) == {
        "/api/v1/health",
        "/api/v1/ready",
        "/api/v1/auth/login",
        "/api/v1/auth/logout",
        "/api/v1/auth/me",
    }
    assert client.get("/api/v1/docs").status_code == 200
    assert client.get("/docs/oauth2-redirect").status_code == 404


def test_metrics_can_be_disabled(make_client: ClientFactory) -> None:
    client = make_client(metrics_enabled=False)
    assert client.get("/metrics").status_code == 404


def test_ready_answers_quickly_when_storage_stalls(make_client: ClientFactory) -> None:
    """A storage endpoint that accepts connections but never responds must not hang /ready."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as silent:
        silent.bind(("127.0.0.1", 0))
        silent.listen(16)  # accepts TCP connections, never sends a byte
        port = silent.getsockname()[1]
        client = make_client(s3_endpoint_url=f"http://127.0.0.1:{port}")
        started = time.monotonic()
        response = client.get("/api/v1/ready")
        elapsed = time.monotonic() - started
    assert response.status_code == 503
    assert response.json()["checks"]["storage"]["ok"] is False
    assert elapsed < 8, f"/ready took {elapsed:.1f}s"
