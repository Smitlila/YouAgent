"""Identifier helpers: time-ordered UUIDv7 primary keys (DECISIONS D-006)."""

from __future__ import annotations

import uuid

from uuid_utils import compat


def new_id() -> uuid.UUID:
    """Return a stdlib `uuid.UUID` (version 7) suitable for primary keys."""
    return compat.uuid7()
