"""Liveness (/health) and readiness (/ready) endpoints. Unauthenticated by design."""

from __future__ import annotations

from collections.abc import Callable

import redis
from fastapi import APIRouter
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from backend.core.errors import ServiceUnavailableError
from backend.core.logging import get_logger
from youagent_api import __version__
from youagent_api.constants import API_PREFIX
from youagent_api.deps import StateDep
from youagent_api.schemas import DependencyCheck, HealthResponse, ReadinessResponse
from youagent_api.state import AppState

router = APIRouter(prefix=API_PREFIX, tags=["health"])
log = get_logger(__name__)


@router.get("/health", response_model=HealthResponse, summary="Liveness probe")
def health() -> HealthResponse:
    return HealthResponse(status="ok", service="youagent-api", version=__version__)


def _check_database(state: AppState) -> dict[str, DependencyCheck]:
    try:
        with state.engine.connect() as conn:
            conn.execute(text("SELECT 1"))
            current = conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
    except SQLAlchemyError as exc:
        log.warning("readiness_database_failed", error=type(exc).__name__)
        return {
            "database": DependencyCheck(ok=False, detail="unreachable"),
            "migrations": DependencyCheck(ok=False, detail="unknown"),
        }
    at_head = current is not None and current == state.migration_head
    return {
        "database": DependencyCheck(ok=True),
        "migrations": DependencyCheck(
            ok=at_head, detail=None if at_head else f"at {current}, expected {state.migration_head}"
        ),
    }


def _check_redis(state: AppState) -> DependencyCheck:
    try:
        state.redis.ping()
    except redis.RedisError as exc:
        log.warning("readiness_redis_failed", error=type(exc).__name__)
        return DependencyCheck(ok=False, detail="unreachable")
    return DependencyCheck(ok=True)


def _check_storage(state: AppState) -> DependencyCheck:
    try:
        state.storage.check()
    except ServiceUnavailableError:
        log.warning("readiness_storage_failed")
        return DependencyCheck(ok=False, detail="unreachable")
    return DependencyCheck(ok=True)


_CHECKS: tuple[Callable[[AppState], dict[str, DependencyCheck]], ...] = (
    _check_database,
    lambda s: {"redis": _check_redis(s)},
    lambda s: {"storage": _check_storage(s)},
)


@router.get(
    "/ready",
    response_model=ReadinessResponse,
    responses={503: {"model": ReadinessResponse, "description": "A dependency is unavailable"}},
    summary="Readiness probe (database, migrations, Redis, object storage)",
)
def ready(state: StateDep) -> JSONResponse:
    checks: dict[str, DependencyCheck] = {}
    for check in _CHECKS:
        checks.update(check(state))
    ok = all(c.ok for c in checks.values())
    body = ReadinessResponse(status="ready" if ok else "not_ready", checks=checks)
    return JSONResponse(body.model_dump(), status_code=200 if ok else 503)
