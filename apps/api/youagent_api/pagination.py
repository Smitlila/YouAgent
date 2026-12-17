"""Cursor pagination (ARCHITECTURE §7): `limit` + opaque `cursor` → `next_cursor`.

IDs are UUIDv7, which sort by creation time, so pages are keyset-ordered by `id`
descending (newest first). The cursor is the last ID of a page, base64url-encoded so
clients treat it as opaque.
"""

from __future__ import annotations

import base64
import binascii
import uuid
from collections.abc import Callable, Sequence
from typing import Annotated, Any

from fastapi import Query
from pydantic import BaseModel
from sqlalchemy import Select
from sqlalchemy.orm import InstrumentedAttribute, Session

from backend.core.errors import ValidationFailedError

DEFAULT_LIMIT = 20
MAX_LIMIT = 100


class Page[T](BaseModel):
    items: list[T]
    next_cursor: str | None


def encode_cursor(value: uuid.UUID) -> str:
    return base64.urlsafe_b64encode(value.bytes).decode().rstrip("=")


def decode_cursor(cursor: str) -> uuid.UUID:
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        return uuid.UUID(bytes=raw)
    except (binascii.Error, ValueError) as exc:
        raise ValidationFailedError("Invalid pagination cursor.") from exc


LimitQuery = Annotated[int, Query(ge=1, le=MAX_LIMIT, description="Page size.")]
CursorQuery = Annotated[
    str | None, Query(max_length=64, description="`next_cursor` from the previous page.")
]


def paginate[M, T](
    db: Session,
    query: Select[M],
    id_column: InstrumentedAttribute[uuid.UUID],
    *,
    limit: int,
    cursor: str | None,
    convert: Callable[[M], T],
) -> Page[T]:
    if cursor is not None:
        query = query.where(id_column < decode_cursor(cursor))
    rows: Sequence[Any] = db.scalars(query.order_by(id_column.desc()).limit(limit + 1)).all()
    items = list(rows[:limit])
    more = len(rows) > limit
    return Page[T](
        items=[convert(row) for row in items],
        next_cursor=encode_cursor(items[-1].id) if more and items else None,
    )
