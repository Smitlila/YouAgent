"""`Idempotency-Key` handling for POST requests that create or change things (D-046).

The first request with a key stores its response in `idempotency_keys`, inside the same
transaction as its effects. A repeat with the same key and the same request replays that
response (same status, same body) without doing anything again. The same key with a
different request is rejected (409). A concurrent duplicate blocks on the unique index
until the first commits, then replays; if the first rolled back, it simply runs.
Keys expire after `idempotency_ttl_hours`.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.core.clock import utcnow
from backend.core.errors import ConflictError, ValidationFailedError
from backend.db.models import IdempotencyKey

_KEY = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")


def fingerprint(method: str, route: str, body: Any) -> str:
    canonical = json.dumps(jsonable_encoder(body), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(f"{method} {route}\n{canonical}".encode()).hexdigest()


@dataclass(slots=True)
class IdempotentRequest:
    """One request's idempotency slot. `replay` is set when a stored response exists."""

    db: Session
    user_id: uuid.UUID
    key: str | None
    fingerprint: str
    ttl_hours: int
    replay: JSONResponse | None = None
    _row: IdempotencyKey | None = None

    def begin(self) -> IdempotentRequest:
        if self.key is None:
            return self
        if not _KEY.fullmatch(self.key):
            raise ValidationFailedError(
                "Idempotency-Key must be 1-128 characters of letters, digits and ._:-"
            )
        now = utcnow()
        self.db.execute(
            delete(IdempotencyKey).where(
                IdempotencyKey.user_id == self.user_id,
                IdempotencyKey.key == self.key,
                IdempotencyKey.expires_at <= now,
            )
        )
        existing = self._existing()
        if existing is None:
            row = IdempotencyKey(
                user_id=self.user_id, key=self.key, fingerprint=self.fingerprint,
                status_code=0, response_body={},
                expires_at=now + timedelta(hours=self.ttl_hours),
            )  # fmt: skip
            try:
                with self.db.begin_nested():
                    self.db.add(row)
                    self.db.flush()
            except IntegrityError:
                # A concurrent request with this key committed first: replay it.
                existing = self._existing()
            else:
                self._row = row
                return self
        if existing is None:  # pragma: no cover - the conflicting row vanished (expired)
            raise ConflictError("A request with this Idempotency-Key is in progress; retry.")
        if existing.fingerprint != self.fingerprint:
            raise ConflictError(
                "This Idempotency-Key was already used for a different request.",
                details={"idempotency_key": self.key},
            )
        self.replay = JSONResponse(
            existing.response_body,
            status_code=existing.status_code,
            headers={"Idempotent-Replayed": "true"},
        )
        return self

    def _existing(self) -> IdempotencyKey | None:
        return self.db.scalar(
            select(IdempotencyKey).where(
                IdempotencyKey.user_id == self.user_id, IdempotencyKey.key == self.key
            )
        )

    def complete(self, status_code: int, body: Any) -> None:
        """Store the response in the same transaction as the request's effects."""
        if self._row is None:
            return
        self._row.status_code = status_code
        self._row.response_body = jsonable_encoder(body)
        self.db.flush()
