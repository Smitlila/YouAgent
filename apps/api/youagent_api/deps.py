"""FastAPI dependencies: resources, database sessions and owner authentication."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Header, Request, Response
from sqlalchemy.orm import Session

from backend.core.errors import ForbiddenError, UnauthenticatedError, ValidationFailedError
from backend.core.settings import Settings
from backend.db.models import User, UserSession
from backend.domain.enums import UserRole
from backend.security.auth import resolve_session
from backend.security.rate_limit import LoginRateLimiter
from backend.security.tokens import token_matches
from backend.workflows.context import WorkflowContext
from youagent_api.idempotency import IdempotentRequest, fingerprint
from youagent_api.state import AppState

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def get_state(request: Request) -> AppState:
    state: AppState = request.app.state.youagent
    return state


StateDep = Annotated[AppState, Depends(get_state)]


def get_settings_dep(state: StateDep) -> Settings:
    return state.settings


def get_db(state: StateDep) -> Iterator[Session]:
    """One session per request; rolled back if the handler raises."""
    session = state.session_factory()
    try:
        yield session
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def get_login_limiter(state: StateDep) -> LoginRateLimiter:
    return LoginRateLimiter(state.redis, state.settings)


SettingsDep = Annotated[Settings, Depends(get_settings_dep)]
DbDep = Annotated[Session, Depends(get_db)]


def client_ip(request: Request) -> str:
    # No reverse proxy is trusted, so forwarded headers are ignored deliberately.
    return request.client.host if request.client else "unknown"


def check_origin(request: Request, settings: Settings) -> None:
    """Reject cross-site requests by Origin (browsers send it on unsafe methods)."""
    origin = request.headers.get("origin")
    if origin is not None and origin not in settings.allowed_origins:
        raise ForbiddenError("Cross-origin request rejected.")


@dataclass(frozen=True, slots=True)
class AuthContext:
    user: User
    session: UserSession


def require_owner(request: Request, db: DbDep, settings: SettingsDep) -> AuthContext:
    """Authenticate (401) before authorizing and checking CSRF (403)."""
    token = request.cookies.get(settings.session_cookie_name)
    resolved = resolve_session(db, token)
    if resolved is None:
        raise UnauthenticatedError("Authentication required.")
    user_session, user = resolved
    if user.role != UserRole.OWNER.value:
        raise ForbiddenError("Owner access required.")
    if request.method not in SAFE_METHODS:
        check_origin(request, settings)
        presented = request.headers.get(settings.csrf_header_name)
        if not token_matches(presented, user_session.csrf_token_hash):
            raise ForbiddenError("Missing or invalid CSRF token.")
    if db.dirty:  # last_seen_at refresh
        db.commit()
    # Sync dependencies run in a worker thread with a copied context, so a contextvar bound
    # here would be lost; request state is shared with RequestContextMiddleware's access log.
    request.state.user_id = str(user.id)
    return AuthContext(user=user, session=user_session)


OwnerDep = Annotated[AuthContext, Depends(require_owner)]


def get_workflow(state: StateDep) -> WorkflowContext:
    return state.workflow


WorkflowDep = Annotated[WorkflowContext, Depends(get_workflow)]

_ETAG = re.compile(r'^(?:W/)?"?r?(\d{1,9})"?$')


def etag(revision: int) -> str:
    return f'"r{revision}"'


def set_etag(response: Response, revision: int) -> None:
    response.headers["ETag"] = etag(revision)


def if_match_revision(
    if_match: Annotated[
        str | None,
        Header(
            alias="If-Match",
            description='The revision you edited, as its ETag (`"r3"`). Required on PATCH.',
        ),
    ] = None,
) -> int | None:
    if if_match is None:
        return None
    match = _ETAG.fullmatch(if_match.strip())
    if match is None:
        raise ValidationFailedError('If-Match must be a revision ETag such as "r3".')
    return int(match.group(1))


IfMatchDep = Annotated[int | None, Depends(if_match_revision)]

IdempotencyKeyHeader = Annotated[
    str | None,
    Header(
        alias="Idempotency-Key",
        description="Repeat-safe key (1-128 of A-Z a-z 0-9 . _ : -). A repeat with the same "
        "key and body replays the first response; a different body is 409.",
    ),
]


def idempotent(
    request: Request,
    db: Session,
    auth: AuthContext,
    settings: Settings,
    *,
    key: str | None,
    body: object,
) -> IdempotentRequest:
    """Claim the request's idempotency slot (a no-op when no key was sent)."""
    route = request.scope.get("route")
    template = getattr(route, "path", request.url.path)
    return IdempotentRequest(
        db=db,
        user_id=auth.user.id,
        key=key,
        fingerprint=fingerprint(request.method, f"{template} {request.url.path}", body),
        ttl_hours=settings.idempotency_ttl_hours,
    ).begin()
