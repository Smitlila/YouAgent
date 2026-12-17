"""Shared router pieces: documented error responses and the commit helper."""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from backend.workers.celery_app import send_via_celery
from backend.workers.outbox import commit_and_kick
from youagent_api.schemas import ErrorResponse
from youagent_api.state import AppState


def errors(*codes: int) -> dict[int | str, dict[str, Any]]:
    """OpenAPI error responses: every route can answer 401/403; add the route's own."""
    return {code: {"model": ErrorResponse} for code in sorted({401, 403, *codes})}


def commit(db: Session, state: AppState) -> None:
    """Commit, then try to hand the staged outbox events to the workers right away."""
    commit_and_kick(
        db, state.session_factory, send_via_celery, max_attempts=state.settings.outbox_max_attempts
    )
