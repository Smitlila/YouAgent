"""Every API route except the explicit public allow-list requires a session."""

from __future__ import annotations

import re
import uuid

from fastapi.testclient import TestClient

PUBLIC = {
    ("GET", "/api/v1/health"),
    ("GET", "/api/v1/ready"),
    ("POST", "/api/v1/auth/login"),
}


def test_all_non_public_routes_require_authentication(client: TestClient) -> None:
    spec = client.get("/api/v1/openapi.json").json()
    checked = 0
    for path, operations in spec["paths"].items():
        concrete = re.sub(r"\{[^}]+\}", str(uuid.uuid4()), path)
        for method in operations:
            verb = method.upper()
            if (verb, path) in PUBLIC:
                continue
            response = client.request(verb, concrete, json={})
            assert response.status_code == 401, f"{verb} {path} -> {response.status_code}"
            checked += 1
    assert checked >= 2  # logout and me today; grows with every phase


def test_public_allow_list_matches_the_spec(client: TestClient) -> None:
    spec = client.get("/api/v1/openapi.json").json()
    operations = {(m.upper(), p) for p, ops in spec["paths"].items() for m in ops}
    assert operations >= PUBLIC
