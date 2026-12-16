"""In-memory mock of `ObjectStorage` for tests and offline mode (no network, no disk)."""

from __future__ import annotations

import hashlib
import threading
from pathlib import Path

from backend.core.errors import NotFoundError, ValidationFailedError
from backend.providers.storage.base import (
    DEFAULT_MAX_READ_BYTES,
    StoredObject,
    validate_key,
    validate_presign_lifetime,
)


class InMemoryStorage:
    """Same contract as `S3Storage`; presigned URLs use the `mock://` scheme."""

    provider = "mock"

    def __init__(self, bucket: str = "youagent-media", *, presign_max_seconds: int = 900) -> None:
        self._bucket = bucket
        self._max_presign = presign_max_seconds
        self._objects: dict[str, tuple[bytes, str]] = {}
        self._lock = threading.Lock()

    @property
    def bucket(self) -> str:
        return self._bucket

    def check(self) -> None:
        return None

    def put_bytes(self, key: str, data: bytes, *, content_type: str) -> StoredObject:
        validate_key(key)
        with self._lock:
            self._objects[key] = (bytes(data), content_type)
        return StoredObject(key=key, size_bytes=len(data), sha256=hashlib.sha256(data).hexdigest())

    def put_file(self, key: str, path: Path, *, content_type: str) -> StoredObject:
        return self.put_bytes(key, path.read_bytes(), content_type=content_type)

    def get_bytes(self, key: str, *, max_bytes: int = DEFAULT_MAX_READ_BYTES) -> bytes:
        validate_key(key)
        with self._lock:
            stored = self._objects.get(key)
        if stored is None:
            raise NotFoundError("Stored object not found.")
        if len(stored[0]) > max_bytes:
            raise ValidationFailedError("Object is too large to load into memory.")
        return stored[0]

    def download_file(self, key: str, destination: Path) -> None:
        destination.write_bytes(self.get_bytes(key, max_bytes=2**63 - 1))

    def exists(self, key: str) -> bool:
        validate_key(key)
        with self._lock:
            return key in self._objects

    def delete(self, key: str) -> None:
        validate_key(key)
        with self._lock:
            self._objects.pop(key, None)

    def presigned_get_url(self, key: str, *, expires_s: int = 300) -> str:
        validate_key(key)
        validate_presign_lifetime(expires_s, self._max_presign)
        return f"mock://{self._bucket}/{key}?expires={expires_s}"
