from __future__ import annotations

import dataclasses
import json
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
    operations = {
        f"{method.upper()} {path.removeprefix('/api/v1')}"
        for path, ops in spec["paths"].items()
        for method in ops
    }
    # Spec §05 plus the supporting endpoints of ARCHITECTURE §7 that exist by M2b.
    assert operations == {
        "GET /health", "GET /ready",
        "POST /auth/login", "POST /auth/logout", "GET /auth/me",
        "GET /channels", "POST /channels", "GET /channels/{channel_id}",
        "PATCH /channels/{channel_id}", "DELETE /channels/{channel_id}",
        "GET /profiles", "POST /profiles", "GET /profiles/{profile_id}",
        "PATCH /profiles/{profile_id}", "DELETE /profiles/{profile_id}",
        "POST /assistant/parse", "POST /briefs",
        "GET /runs", "POST /runs", "GET /runs/{run_id}", "GET /runs/{run_id}/events",
        "POST /runs/{run_id}/cancel", "POST /runs/{run_id}/retry",
        "POST /runs/{run_id}/approve-spend",
        "GET /scripts/{script_id}", "PATCH /scripts/{script_id}",
        "GET /storyboards/{storyboard_id}", "PATCH /storyboards/{storyboard_id}",
        "POST /scenes/{scene_id}/regenerate",
        "GET /metadata/{metadata_id}", "PATCH /metadata/{metadata_id}",
        "GET /assets", "GET /assets/{asset_id}", "GET /renders", "GET /renders/{render_id}",
        "POST /renders/{render_id}/approve", "POST /publish-jobs",
        "GET /analytics", "GET /budget", "GET /audit", "GET /topics", "GET /providers",
    }  # fmt: skip
    assert "Idempotency-Key" in json.dumps(spec)
    assert "If-Match" in json.dumps(spec)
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
