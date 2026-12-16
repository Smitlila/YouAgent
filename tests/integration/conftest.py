"""Integration fixtures: real PostgreSQL, Redis and Garage (start them with `make up`).

Safety: these fixtures refuse to run unless settings point at the dedicated
`youagent_test` database and Redis logical DB 15, because they truncate tables
and flush Redis between tests. Missing infrastructure fails the run loudly; it
is never skipped.
"""

from __future__ import annotations

import socket
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import psycopg
import pytest
import redis
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from psycopg import sql
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session, sessionmaker
from youagent_api.main import create_app

from backend.core.settings import Settings, get_settings
from backend.db.base import Base
from backend.db.session import create_db_engine, create_session_factory
from backend.providers.storage.s3 import S3Storage
from backend.security.auth import create_owner_account
from tests.conftest import TEST_DB_NAME

ROOT = Path(__file__).resolve().parents[2]
INFRA_HINT = (
    "Integration infrastructure is unavailable. Start it with `make up` "
    "(or `docker compose up -d --wait postgres redis garage`) and retry."
)
OWNER_EMAIL = "owner@example.com"
OWNER_PASSWORD = "integration-test-password"


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        if Path(str(item.fspath)).is_relative_to(Path(__file__).parent):
            item.add_marker(pytest.mark.integration)


def closed_port() -> int:
    """A local TCP port with nothing listening on it."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port: int = sock.getsockname()[1]
    return port


def alembic_config() -> Config:
    return Config(str(ROOT / "alembic.ini"))


@pytest.fixture(scope="session")
def settings() -> Settings:
    current = get_settings()
    if (current.db_name, current.redis_db, current.environment) != (TEST_DB_NAME, 15, "test"):
        pytest.fail("Refusing to run integration tests against non-test resources.")
    return current


def _ensure_test_database(settings: Settings) -> None:
    try:
        with psycopg.connect(
            host=settings.db_host,
            port=settings.db_port,
            user=settings.db_user,
            password=settings.db_password.get_secret_value(),
            dbname="postgres",
            connect_timeout=5,
            autocommit=True,
        ) as conn:
            found = conn.execute(
                "SELECT 1 FROM pg_database WHERE datname = %s", (TEST_DB_NAME,)
            ).fetchone()
            if found is None:
                conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(TEST_DB_NAME)))
    except psycopg.OperationalError as exc:
        pytest.fail(f"{INFRA_HINT} (PostgreSQL: {type(exc).__name__})")


@pytest.fixture(scope="session")
def engine(settings: Settings) -> Iterator[Engine]:
    _ensure_test_database(settings)
    command.upgrade(alembic_config(), "head")
    db_engine = create_db_engine(settings)
    yield db_engine
    db_engine.dispose()


@pytest.fixture(scope="session")
def session_factory(engine: Engine) -> sessionmaker[Session]:
    return create_session_factory(engine)


@pytest.fixture
def db(session_factory: sessionmaker[Session]) -> Iterator[Session]:
    with session_factory() as session:
        yield session


@pytest.fixture(scope="session")
def redis_client(settings: Settings) -> Iterator[redis.Redis]:
    client = redis.Redis.from_url(settings.redis_url, socket_timeout=3, socket_connect_timeout=3)
    try:
        client.ping()
    except redis.RedisError as exc:
        pytest.fail(f"{INFRA_HINT} (Redis: {type(exc).__name__})")
    yield client
    client.close()


@pytest.fixture(scope="session")
def storage(settings: Settings) -> S3Storage:
    store = S3Storage(settings)
    try:
        store.check()
    except Exception as exc:
        pytest.fail(f"{INFRA_HINT} (Garage: {type(exc).__name__})")
    return store


@pytest.fixture(autouse=True)
def _clean_state(engine: Engine, redis_client: redis.Redis) -> Iterator[None]:
    """Each test starts and ends with empty tables and an empty Redis test DB."""
    yield
    tables = ", ".join(f'"{t.name}"' for t in Base.metadata.sorted_tables)
    with engine.begin() as conn:
        conn.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
        # LangGraph checkpoints (migration 0003), if the schema exists at this point.
        checkpoint_tables = (
            conn.execute(
                text(
                    "SELECT tablename FROM pg_tables WHERE schemaname = 'langgraph' "
                    "AND tablename <> 'checkpoint_migrations'"
                )
            )
            .scalars()
            .all()
        )
        if checkpoint_tables:
            names = ", ".join(f'langgraph."{name}"' for name in checkpoint_tables)
            conn.execute(text(f"TRUNCATE {names}"))
    redis_client.flushdb()


@pytest.fixture
def s3_prefix(storage: S3Storage) -> Iterator[str]:
    """A unique key prefix; every object under it is deleted after the test."""
    prefix = f"tests/{uuid.uuid4().hex}"
    yield prefix
    client = storage._client
    listed = client.list_objects_v2(Bucket=storage.bucket, Prefix=prefix + "/")
    for obj in listed.get("Contents", []):
        client.delete_object(Bucket=storage.bucket, Key=obj["Key"])


@dataclass(frozen=True, slots=True)
class Owner:
    id: uuid.UUID
    email: str
    password: str


@pytest.fixture
def owner(db: Session) -> Owner:
    user = create_owner_account(
        db, email=OWNER_EMAIL, password=OWNER_PASSWORD, display_name="Owner"
    )
    db.commit()
    return Owner(id=user.id, email=OWNER_EMAIL, password=OWNER_PASSWORD)


ClientFactory = Callable[..., TestClient]


@pytest.fixture
def make_client(settings: Settings, engine: Engine) -> Iterator[ClientFactory]:
    """Build API clients; keyword arguments override settings (e.g. a dead Redis port)."""
    stack: list[TestClient] = []

    def factory(**overrides: object) -> TestClient:
        app_settings = settings.model_copy(update=overrides) if overrides else settings
        client = TestClient(create_app(app_settings))
        client.__enter__()
        stack.append(client)
        return client

    yield factory
    for client in reversed(stack):
        client.__exit__(None, None, None)


@pytest.fixture
def client(make_client: ClientFactory) -> TestClient:
    return make_client()


def login(client: TestClient, owner: Owner) -> str:
    """Log in and return the CSRF token."""
    response = client.post(
        "/api/v1/auth/login", json={"email": owner.email, "password": owner.password}
    )
    assert response.status_code == 200, response.text
    token: str = response.json()["csrf_token"]
    return token
