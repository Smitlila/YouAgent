"""Owner accounts and server-side sessions (D-012).

Sessions are opaque random tokens stored as SHA-256 digests, with a per-session
CSRF token (synchronizer pattern, also mirrored in a readable cookie for the SPA).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.core.clock import utcnow
from backend.core.errors import ConflictError, ValidationFailedError
from backend.core.settings import Settings
from backend.db.models import AuditEvent, User, UserSession
from backend.domain.enums import ActorType, UserRole
from backend.security.passwords import (
    burn_verification_time,
    hash_password,
    needs_rehash,
    rehash_password,
    verify_password,
)
from backend.security.tokens import hash_token, new_token

_EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,189}\.[^@\s]{2,63}$")
_SESSION_TOUCH_INTERVAL = timedelta(minutes=5)


def normalize_email(email: str) -> str:
    value = email.strip().lower()
    if len(value) > 254 or not _EMAIL.fullmatch(value):
        raise ValidationFailedError("A valid email address is required.")
    return value


def create_owner_account(
    session: Session, *, email: str, password: str, display_name: str | None = None
) -> User:
    """Create the single owner. The caller commits."""
    normalized = normalize_email(email)
    existing_owner = session.scalar(
        select(func.count()).select_from(User).where(User.role == UserRole.OWNER.value)
    )
    if existing_owner:
        raise ConflictError("An owner account already exists.")
    user = User(
        email=normalized,
        password_hash=hash_password(password),
        display_name=display_name,
        role=UserRole.OWNER.value,
    )
    session.add(user)
    session.flush()
    session.add(
        AuditEvent(
            actor_type=ActorType.SYSTEM.value,
            action="owner.created",
            target_type="user",
            target_id=user.id,
            summary="Owner account created via CLI.",
        )
    )
    return user


def authenticate(session: Session, *, email: str, password: str) -> User | None:
    """Return the active user for valid credentials, else None (timing-equalized)."""
    try:
        normalized = normalize_email(email)
    except ValidationFailedError:
        burn_verification_time(password)
        return None
    user = session.scalar(select(User).where(func.lower(User.email) == normalized))
    if user is None or not user.is_active:
        burn_verification_time(password)
        return None
    if not verify_password(user.password_hash, password):
        return None
    if needs_rehash(user.password_hash):
        user.password_hash = rehash_password(password)
    return user


@dataclass(frozen=True, slots=True)
class IssuedSession:
    session_token: str
    csrf_token: str
    record: UserSession


def issue_session(
    session: Session, user: User, settings: Settings, *, user_agent: str | None
) -> IssuedSession:
    now = utcnow()
    token, csrf = new_token(), new_token()
    record = UserSession(
        user_id=user.id,
        token_hash=hash_token(token),
        csrf_token_hash=hash_token(csrf),
        expires_at=now + timedelta(hours=settings.session_ttl_hours),
        last_seen_at=now,
        user_agent=(user_agent or "")[:256] or None,
    )
    user.last_login_at = now
    session.add(record)
    session.flush()
    return IssuedSession(session_token=token, csrf_token=csrf, record=record)


def resolve_session(session: Session, token: str | None) -> tuple[UserSession, User] | None:
    """Look up a live session by its raw token; refreshes `last_seen_at` periodically."""
    if not token or len(token) > 256:
        return None
    now = utcnow()
    row = session.execute(
        select(UserSession, User)
        .join(User, User.id == UserSession.user_id)
        .where(
            UserSession.token_hash == hash_token(token),
            UserSession.revoked_at.is_(None),
            UserSession.expires_at > now,
            User.is_active.is_(True),
        )
    ).first()
    if row is None:
        return None
    user_session, user = row
    if now - user_session.last_seen_at > _SESSION_TOUCH_INTERVAL:
        user_session.last_seen_at = now
    return user_session, user


def revoke_session(user_session: UserSession) -> None:
    if user_session.revoked_at is None:
        user_session.revoked_at = utcnow()
