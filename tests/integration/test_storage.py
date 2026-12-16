from __future__ import annotations

import hashlib
import os
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from backend.core.errors import NotFoundError, ValidationFailedError
from backend.providers.storage.s3 import S3Storage


def _fetch(url: str) -> tuple[int, bytes]:
    try:
        with urllib.request.urlopen(url, timeout=10) as response:  # noqa: S310 - local Garage
            return int(response.status), response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def test_put_get_exists_delete(storage: S3Storage, s3_prefix: str) -> None:
    key = f"{s3_prefix}/hello.txt"
    stored = storage.put_bytes(key, b"hello garage", content_type="text/plain")
    assert stored.sha256 == hashlib.sha256(b"hello garage").hexdigest()
    assert stored.size_bytes == 12
    assert storage.exists(key)
    assert storage.get_bytes(key) == b"hello garage"
    with pytest.raises(ValidationFailedError):
        storage.get_bytes(key, max_bytes=5)
    storage.delete(key)
    assert not storage.exists(key)
    with pytest.raises(NotFoundError):
        storage.get_bytes(key)


def test_multipart_upload_and_download_round_trip(
    storage: S3Storage, s3_prefix: str, tmp_path: Path
) -> None:
    source = tmp_path / "large.bin"
    data = os.urandom(9 * 1024 * 1024 + 123)  # above the 8 MiB multipart threshold
    source.write_bytes(data)
    key = f"{s3_prefix}/large.bin"
    stored = storage.put_file(key, source, content_type="application/octet-stream")
    assert stored.size_bytes == len(data)
    assert stored.sha256 == hashlib.sha256(data).hexdigest()

    target = tmp_path / "copy.bin"
    storage.download_file(key, target)
    assert hashlib.sha256(target.read_bytes()).hexdigest() == stored.sha256
    with pytest.raises(NotFoundError):
        storage.download_file(f"{s3_prefix}/missing.bin", tmp_path / "missing.bin")


def test_presigned_url_works_then_expires(storage: S3Storage, s3_prefix: str) -> None:
    key = f"{s3_prefix}/clip.txt"
    storage.put_bytes(key, b"presigned", content_type="text/plain")
    status, body = _fetch(storage.presigned_get_url(key, expires_s=60))
    assert (status, body) == (200, b"presigned"), (status, body[:200])

    # The URL is signed with the host clock and checked with the Docker VM clock, which can
    # drift (e.g. after the laptop sleeps), so poll instead of relying on one exact sleep.
    short = storage.presigned_get_url(key, expires_s=1)
    deadline = time.monotonic() + 15
    status, error = _fetch(short)
    while status == 200 and time.monotonic() < deadline:
        time.sleep(0.5)
        status, error = _fetch(short)
    # AWS answers 403 "Request has expired"; Garage answers 400 "Date is too old".
    assert status in {400, 403}, (status, error[:200])
    assert b"expired" in error or b"too old" in error, error[:200]

    tampered = storage.presigned_get_url(key, expires_s=60).replace("clip.txt", "clip.TXT")
    status, error = _fetch(tampered)
    assert status in {403, 404}, (status, error[:200])


def test_unsigned_access_is_denied(storage: S3Storage, s3_prefix: str) -> None:
    key = f"{s3_prefix}/private.txt"
    storage.put_bytes(key, b"private", content_type="text/plain")
    url = storage.presigned_get_url(key, expires_s=60).split("?", 1)[0]
    assert _fetch(url)[0] == 403
