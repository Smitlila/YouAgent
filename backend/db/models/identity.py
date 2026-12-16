"""Users and server-side sessions."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import Boolean, ForeignKey, Index, String, text, true
from sqlalchemy.orm import Mapped, mapped_column

from backend.db.base import Model, enum_check
from backend.domain.enums import UserRole


class User(Model):
    __tablename__ = "users"
    __table_args__ = (
        enum_check("role", UserRole),
        # Case-insensitive uniqueness on the email column itself.
        Index("uq_users_email_lower", text("lower(email)"), unique=True),
        # At most one owner (the single-owner rule is enforced by the database, not only code).
        Index(
            "uq_users_single_owner", "role", unique=True, postgresql_where=text("role = 'owner'")
        ),
    )

    email: Mapped[str] = mapped_column(String(254))
    password_hash: Mapped[str] = mapped_column(String(255))
    display_name: Mapped[str | None] = mapped_column(String(120))
    role: Mapped[str] = mapped_column(String(16), default=UserRole.OWNER.value)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())
    last_login_at: Mapped[datetime | None]


class UserSession(Model):
    """A login session. Only SHA-256 hashes of the session and CSRF tokens are stored."""

    __tablename__ = "sessions"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    csrf_token_hash: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[datetime] = mapped_column(index=True)
    last_seen_at: Mapped[datetime]
    revoked_at: Mapped[datetime | None]
    user_agent: Mapped[str | None] = mapped_column(String(256))
