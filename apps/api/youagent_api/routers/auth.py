"""Owner login/logout/me. Mutations need a session and CSRF token (except login)."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, Response, status

from backend.core.errors import UnauthenticatedError
from backend.db.models import AuditEvent
from backend.domain.enums import ActorType
from backend.security.auth import authenticate, issue_session, revoke_session
from backend.security.rate_limit import LoginRateLimiter
from youagent_api.constants import API_PREFIX
from youagent_api.deps import (
    DbDep,
    OwnerDep,
    SettingsDep,
    check_origin,
    client_ip,
    get_login_limiter,
)
from youagent_api.schemas import ErrorResponse, LoginRequest, LoginResponse, UserOut

router = APIRouter(prefix=f"{API_PREFIX}/auth", tags=["auth"])

_ERRORS: dict[int | str, dict[str, Any]] = {
    401: {"model": ErrorResponse},
    403: {"model": ErrorResponse},
    429: {"model": ErrorResponse},
    503: {"model": ErrorResponse},
}


@router.post("/login", response_model=LoginResponse, responses=_ERRORS, summary="Log in")
def login(
    *,
    body: LoginRequest,
    request: Request,
    response: Response,
    db: DbDep,
    settings: SettingsDep,
    limiter: Annotated[LoginRateLimiter, Depends(get_login_limiter)],
) -> LoginResponse:
    check_origin(request, settings)
    ip = client_ip(request)
    limiter.hit(email=body.email, ip=ip)

    user = authenticate(db, email=body.email, password=body.password)
    if user is None:
        db.add(AuditEvent(actor_type=ActorType.SYSTEM.value, action="auth.login_failed"))
        db.commit()
        raise UnauthenticatedError("Invalid email or password.")

    issued = issue_session(db, user, settings, user_agent=request.headers.get("user-agent"))
    db.add(
        AuditEvent(
            actor_type=ActorType.USER.value,
            actor_user_id=user.id,
            action="auth.login",
            target_type="session",
            target_id=issued.record.id,
        )
    )
    db.commit()
    limiter.record_success(email=body.email)

    max_age = settings.session_ttl_hours * 3600
    response.set_cookie(
        settings.session_cookie_name,
        issued.session_token,
        max_age=max_age,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        path="/",
    )
    response.set_cookie(
        settings.csrf_cookie_name,
        issued.csrf_token,
        max_age=max_age,
        httponly=False,
        secure=settings.cookie_secure,
        samesite="lax",
        path="/",
    )
    return LoginResponse(
        user=UserOut.model_validate(user),
        csrf_token=issued.csrf_token,
        expires_at=issued.record.expires_at,
    )


@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=_ERRORS,
    summary="Log out (revokes the current session)",
)
def logout(auth: OwnerDep, db: DbDep, settings: SettingsDep) -> Response:
    revoke_session(auth.session)
    db.add(
        AuditEvent(
            actor_type=ActorType.USER.value,
            actor_user_id=auth.user.id,
            action="auth.logout",
            target_type="session",
            target_id=auth.session.id,
        )
    )
    db.commit()
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    response.delete_cookie(settings.session_cookie_name, path="/")
    response.delete_cookie(settings.csrf_cookie_name, path="/")
    return response


@router.get("/me", response_model=UserOut, responses=_ERRORS, summary="Current owner")
def me(auth: OwnerDep) -> UserOut:
    return UserOut.model_validate(auth.user)
