"""Vendor-neutral object storage interface, shared types and key rules."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from backend.core.errors import ValidationFailedError

MiB = 1024 * 1024
DEFAULT_MAX_READ_BYTES = 64 * MiB
_KEY = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,511}$")


@dataclass(frozen=True, slots=True)
class StoredObject:
    key: str
    size_bytes: int
    sha256: str


def validate_key(key: str) -> str:
    """Keys are relative, ASCII and traversal-free (never derived from user-supplied paths)."""
    if not _KEY.fullmatch(key) or ".." in key.split("/") or "//" in key or key.endswith("/"):
        raise ValidationFailedError("Invalid storage key.", details={"key": key[:80]})
    return key


def validate_presign_lifetime(expires_s: int, max_seconds: int) -> None:
    if not 1 <= expires_s <= max_seconds:
        raise ValidationFailedError(
            f"Presigned URL lifetime must be between 1 and {max_seconds} seconds."
        )


class ObjectStorage(Protocol):
    """Implementations: `S3Storage` (Garage/S3) and `InMemoryStorage` (mock).

    Errors: invalid keys and oversized reads raise `ValidationFailedError`, missing objects
    `NotFoundError`, and backend failures `ServiceUnavailableError`. Deleting a missing
    object succeeds (S3 semantics).
    """

    @property
    def bucket(self) -> str: ...

    def check(self) -> None: ...

    def put_bytes(self, key: str, data: bytes, *, content_type: str) -> StoredObject: ...

    def put_file(self, key: str, path: Path, *, content_type: str) -> StoredObject: ...

    def get_bytes(self, key: str, *, max_bytes: int = DEFAULT_MAX_READ_BYTES) -> bytes: ...

    def download_file(self, key: str, destination: Path) -> None: ...

    def exists(self, key: str) -> bool: ...

    def delete(self, key: str) -> None: ...

    def presigned_get_url(self, key: str, *, expires_s: int = 300) -> str: ...
