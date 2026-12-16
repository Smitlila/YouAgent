from __future__ import annotations

import io
import json
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import redis
from argon2 import PasswordHasher
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from backend.core.clock import utcnow
from backend.core.errors import RateLimitedError
from backend.core.logging import configure_logging
from backend.core.settings import Settings
from backend.db.models import AuditEvent, User, UserSession
from backend.security.rate_limit import LoginRateLimiter
from backend.security.tokens import hash_token
from tests.integration.conftest import ClientFactory, Owner, closed_port, login

LOGIN = "/api/v1/auth/login"
LOGOUT = "/api/v1/auth/logout"
ME = "/api/v1/auth/me"


def _actions(db: Session) -> list[str]:
    return list(db.scalars(select(AuditEvent.action).order_by(AuditEvent.created_at)))


def test_login_sets_secure_cookies_and_returns_csrf(
    client: TestClient, owner: Owner, db: Session
) -> None:
    response = client.post(
        LOGIN, json={"email": "  OWNER@example.com ", "password": owner.password}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["user"]["email"] == owner.email
    assert body["user"]["role"] == "owner"
    assert "password_hash" not in body["user"]

    cookies = {c.split("=", 1)[0]: c for c in response.headers.get_list("set-cookie")}
    session_cookie, csrf_cookie = cookies["ya_session"], cookies["ya_csrf"]
    assert "HttpOnly" in session_cookie
    assert "HttpOnly" not in csrf_cookie
    for cookie in (session_cookie, csrf_cookie):
        assert "SameSite=lax" in cookie
        assert "Path=/" in cookie
        assert "Max-Age=43200" in cookie
    assert f"ya_csrf={body['csrf_token']}" in csrf_cookie

    # Only digests are stored, never the raw tokens.
    raw_session = client.cookies["ya_session"]
    stored = db.scalars(select(UserSession)).one()
    assert stored.token_hash == hash_token(raw_session)
    assert stored.csrf_token_hash == hash_token(body["csrf_token"])
    assert stored.user_agent == "testclient"
    assert db.scalars(select(User.last_login_at)).one() is not None
    assert _actions(db) == ["owner.created", "auth.login"]

    me = client.get(ME)
    assert me.status_code == 200
    assert me.json()["email"] == owner.email


def test_wrong_password_and_unknown_user_are_indistinguishable(
    client: TestClient, owner: Owner, db: Session
) -> None:
    wrong = client.post(LOGIN, json={"email": owner.email, "password": "not-the-password"})
    unknown = client.post(LOGIN, json={"email": "nobody@example.com", "password": "whatever-pass"})
    malformed = client.post(LOGIN, json={"email": "not-an-email", "password": "whatever-pass"})
    for response in (wrong, unknown, malformed):
        assert response.status_code == 401
        assert response.json()["error"]["message"] == "Invalid email or password."
        assert "set-cookie" not in response.headers
    assert _actions(db).count("auth.login_failed") == 3


def test_inactive_user_cannot_log_in_and_loses_sessions(
    client: TestClient, owner: Owner, db: Session
) -> None:
    login(client, owner)
    db.execute(update(User).values(is_active=False))
    db.commit()
    assert client.get(ME).status_code == 401
    assert (
        client.post(LOGIN, json={"email": owner.email, "password": owner.password}).status_code
        == 401
    )


def test_login_rejects_foreign_origin(client: TestClient, owner: Owner) -> None:
    response = client.post(
        LOGIN,
        json={"email": owner.email, "password": owner.password},
        headers={"origin": "https://evil.example"},
    )
    assert response.status_code == 403
    allowed = client.post(
        LOGIN,
        json={"email": owner.email, "password": owner.password},
        headers={"origin": "http://localhost:3000"},
    )
    assert allowed.status_code == 200


def test_unauthenticated_requests_get_401_before_csrf(client: TestClient) -> None:
    assert client.get(ME).status_code == 401
    response = client.post(LOGOUT)  # no session and no CSRF token: authentication first
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthenticated"


def test_mutations_require_valid_csrf_and_origin(client: TestClient, owner: Owner) -> None:
    csrf = login(client, owner)
    missing = client.post(LOGOUT)
    assert missing.status_code == 403
    assert missing.json()["error"]["message"] == "Missing or invalid CSRF token."
    assert client.post(LOGOUT, headers={"X-CSRF-Token": "forged"}).status_code == 403
    foreign = client.post(LOGOUT, headers={"X-CSRF-Token": csrf, "origin": "https://evil.example"})
    assert foreign.status_code == 403
    assert client.get(ME).status_code == 200  # still logged in after rejected attempts


def test_logout_revokes_the_session(client: TestClient, owner: Owner, db: Session) -> None:
    csrf = login(client, owner)
    raw_session = client.cookies["ya_session"]
    response = client.post(LOGOUT, headers={"X-CSRF-Token": csrf})
    assert response.status_code == 204
    assert all("Max-Age=0" in c for c in response.headers.get_list("set-cookie"))
    assert db.scalars(select(UserSession.revoked_at)).one() is not None
    assert "auth.logout" in _actions(db)
    # Replaying the old cookie no longer works.
    client.cookies.set("ya_session", raw_session)
    assert client.get(ME).status_code == 401


def test_expired_session_is_rejected(client: TestClient, owner: Owner, db: Session) -> None:
    login(client, owner)
    db.execute(update(UserSession).values(expires_at=utcnow() - timedelta(seconds=1)))
    db.commit()
    assert client.get(ME).status_code == 401


def test_last_seen_is_refreshed_periodically(client: TestClient, owner: Owner, db: Session) -> None:
    login(client, owner)
    stale = utcnow() - timedelta(minutes=10)
    db.execute(update(UserSession).values(last_seen_at=stale))
    db.commit()
    assert client.get(ME).status_code == 200
    db.expire_all()
    assert db.scalars(select(UserSession.last_seen_at)).one() > stale


def test_garbage_session_cookie_is_401(client: TestClient) -> None:
    client.cookies.set("ya_session", "x" * 300)
    assert client.get(ME).status_code == 401


def test_login_is_rate_limited_per_email(make_client: ClientFactory, owner: Owner) -> None:
    client = make_client(login_max_attempts_per_email=2, login_window_seconds=60)
    for _ in range(2):
        assert (
            client.post(
                LOGIN, json={"email": owner.email, "password": "wrong-password"}
            ).status_code
            == 401
        )
    limited = client.post(LOGIN, json={"email": owner.email, "password": owner.password})
    assert limited.status_code == 429
    assert 0 < int(limited.headers["retry-after"]) <= 60
    assert limited.json()["error"]["code"] == "rate_limited"
    # Other accounts from the same client are still allowed (until the IP limit).
    other = client.post(LOGIN, json={"email": "other@example.com", "password": "wrong-password"})
    assert other.status_code == 401


def test_login_is_rate_limited_per_ip(make_client: ClientFactory, owner: Owner) -> None:
    client = make_client(login_max_attempts_per_ip=3, login_window_seconds=60)
    for i in range(3):
        client.post(LOGIN, json={"email": f"user{i}@example.com", "password": "wrong-password"})
    assert (
        client.post(LOGIN, json={"email": owner.email, "password": owner.password}).status_code
        == 429
    )


def test_successful_login_resets_the_email_counter(
    make_client: ClientFactory, owner: Owner
) -> None:
    client = make_client(login_max_attempts_per_email=2, login_window_seconds=60)
    client.post(LOGIN, json={"email": owner.email, "password": "wrong-password"})
    assert (
        client.post(LOGIN, json={"email": owner.email, "password": owner.password}).status_code
        == 200
    )
    client.post(LOGIN, json={"email": owner.email, "password": "wrong-password"})
    assert (
        client.post(LOGIN, json={"email": owner.email, "password": owner.password}).status_code
        == 200
    )


def test_login_fails_closed_when_redis_is_down(make_client: ClientFactory, owner: Owner) -> None:
    client = make_client(redis_port=closed_port(), redis_timeout_s=1.0)
    response = client.post(LOGIN, json={"email": owner.email, "password": owner.password})
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "service_unavailable"
    assert "set-cookie" not in response.headers


def test_login_body_is_validated_without_echo(client: TestClient) -> None:
    response = client.post(LOGIN, json={"email": "owner@example.com", "password": "", "extra": 1})
    assert response.status_code == 422
    assert "extra" in response.text  # field name is reported...
    oversized = client.post(
        LOGIN,
        content=b"{" + b" " * (1024 * 1024 + 1) + b"}",
        headers={"content-type": "application/json"},
    )
    assert oversized.status_code == 413


def test_concurrent_guesses_cannot_exceed_the_limit(
    settings: Settings, redis_client: redis.Redis
) -> None:
    limiter = LoginRateLimiter(
        redis_client,
        settings.model_copy(update={"login_max_attempts_per_email": 5}),
    )
    barrier = threading.Barrier(40)

    def attempt() -> bool:
        barrier.wait()
        try:
            limiter.hit(email="owner@example.com", ip="203.0.113.7")
        except RateLimitedError:
            return False
        return True

    with ThreadPoolExecutor(max_workers=40) as pool:
        allowed = sum(pool.map(lambda _: attempt(), range(40)))
    assert allowed == 5


def test_access_log_carries_user_id(client: TestClient, owner: Owner) -> None:
    configure_logging(level="INFO", json=True, force=True)
    buffer = io.StringIO()
    handler = logging.getLogger().handlers[0]
    assert isinstance(handler, logging.StreamHandler)
    handler.setStream(buffer)
    try:
        login(client, owner)
        client.get(ME)
    finally:
        configure_logging(level="WARNING", json=False, force=True)
    lines = [json.loads(line) for line in buffer.getvalue().splitlines() if line.startswith("{")]
    me_line = next(e for e in lines if e["event"] == "http_request" and e["route"] == ME)
    assert me_line["user_id"] == str(owner.id)
    login_line = next(e for e in lines if e["event"] == "http_request" and e["route"] == LOGIN)
    assert "user_id" not in login_line


def test_outdated_hash_is_upgraded_without_policy_check(client: TestClient, db: Session) -> None:
    weak_params = PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1)
    legacy_password = "legacy-pass"  # 11 chars: shorter than today's 12-character policy
    db.add(User(email="owner@example.com", password_hash=weak_params.hash(legacy_password)))
    db.commit()
    response = client.post(LOGIN, json={"email": "owner@example.com", "password": legacy_password})
    assert response.status_code == 200, response.text
    db.expire_all()
    upgraded = db.scalars(select(User.password_hash)).one()
    assert upgraded.startswith("$argon2id$")
    assert "m=8192" not in upgraded
