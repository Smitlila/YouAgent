"""FastAPI application factory. Run: `uvicorn youagent_api.main:create_app --factory`."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from importlib.resources import files

import redis
from alembic.script import ScriptDirectory
from fastapi import FastAPI
from fastapi.responses import Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from backend.budget.guard import BudgetGuard
from backend.core.logging import configure_logging, get_logger
from backend.core.metrics import REGISTRY
from backend.core.settings import Settings, get_settings
from backend.db.session import create_db_engine, create_session_factory
from backend.providers.registry import ProviderRegistry
from backend.providers.storage.s3 import S3Storage
from backend.workflows.context import WorkflowContext
from youagent_api import __version__
from youagent_api.constants import API_PREFIX, MAX_REQUEST_BODY_BYTES
from youagent_api.errors import install_error_handlers
from youagent_api.middleware import MaxBodySizeMiddleware, RequestContextMiddleware
from youagent_api.routers import (
    assistant,
    auth,
    channels,
    content,
    health,
    media,
    ops,
    runs,
)
from youagent_api.state import AppState

log = get_logger(__name__)


def migration_head() -> str | None:
    script = ScriptDirectory(str(files("backend.db") / "migrations"))
    return script.get_current_head()


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(level=settings.log_level, json=settings.log_json)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = create_db_engine(settings)
        client = redis.Redis.from_url(
            settings.redis_url,
            socket_timeout=settings.redis_timeout_s,
            socket_connect_timeout=settings.redis_timeout_s,
            health_check_interval=30,
        )
        sessions = create_session_factory(engine)
        storage = S3Storage(settings)
        registry = ProviderRegistry.from_settings(settings)
        app.state.youagent = AppState(
            settings=settings,
            engine=engine,
            session_factory=sessions,
            redis=client,
            storage=storage,
            migration_head=migration_head(),
            # Used for quotes and edits only; the API never calls a provider itself.
            workflow=WorkflowContext(
                settings=settings,
                sessions=sessions,
                registry=registry,
                storage=storage,
                guard=BudgetGuard(sessions, retry_margin_pct=registry.retry_margin_pct),
            ),
        )
        log.info("api_started", environment=settings.environment, live_mode=settings.live_mode)
        try:
            yield
        finally:
            client.close()
            engine.dispose()
            log.info("api_stopped")

    app = FastAPI(
        title="YouAgent API",
        version=__version__,
        description=(
            "Owner-only API for the YouAgent studio. Authenticate with `POST /api/v1/auth/login`; "
            "send the returned CSRF token as `X-CSRF-Token` on every mutating request. "
            'Errors use the envelope `{"error": {code, message, details, correlation_id}}`. '
            "Lists are cursor-paginated (`limit`, `cursor` → `next_cursor`). POSTs that create "
            "or change things accept an `Idempotency-Key` header; PATCH requires `If-Match` "
            'with the revision ETag (`"r3"`). See docs/API.md.'
        ),
        openapi_url=f"{API_PREFIX}/openapi.json",
        docs_url=f"{API_PREFIX}/docs",
        redoc_url=None,
        swagger_ui_oauth2_redirect_url=None,
        lifespan=lifespan,
    )
    install_error_handlers(app)
    app.add_middleware(MaxBodySizeMiddleware, max_bytes=MAX_REQUEST_BODY_BYTES)
    app.add_middleware(RequestContextMiddleware)

    # Routers declare their full /api/v1 prefix so route templates are unambiguous.
    app.include_router(health.router)
    app.include_router(auth.router)
    for module in (channels, assistant, runs, content, media, ops):
        app.include_router(module.router)

    if settings.metrics_enabled:

        @app.get("/metrics", include_in_schema=False)
        def metrics() -> Response:
            return Response(generate_latest(REGISTRY), media_type=CONTENT_TYPE_LATEST)

    return app
