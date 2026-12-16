from __future__ import annotations

import hashlib
import socket
from collections.abc import Callable
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from backend.core.errors import ServiceUnavailableError, ValidationFailedError
from backend.providers.storage.base import validate_key
from backend.providers.storage.s3 import S3Storage, _sha256_file
from tests.conftest import make_settings


@pytest.mark.parametrize("key", ["runs/0190/render.mp4", "a", "assets/x_y-z.1/file.wav", "A" * 512])
def test_valid_keys(key: str) -> None:
    assert validate_key(key) == key


@pytest.mark.parametrize(
    "key",
    [
        "",
        "/abs/path",
        "../escape",
        "a/../b",
        "a//b",
        "dir/",
        "a\\b",
        "spa ce",
        "A" * 513,
        ".hidden",
        "a/b?c",
        "ünicode",
    ],
)
def test_invalid_keys(key: str) -> None:
    with pytest.raises(ValidationFailedError):
        validate_key(key)


def test_presigned_url_targets_public_endpoint_and_is_bounded() -> None:
    storage = S3Storage(
        make_settings(
            s3_endpoint_url="http://garage:3900",
            s3_public_endpoint_url="http://127.0.0.1:53900",
            s3_presign_max_seconds=600,
        )
    )
    url = storage.presigned_get_url("runs/x/final.mp4", expires_s=120)
    parts = urlsplit(url)
    assert parts.netloc == "127.0.0.1:53900"
    assert parts.path == f"/{storage.bucket}/runs/x/final.mp4"
    query = parse_qs(parts.query)
    assert query["X-Amz-Expires"] == ["120"]
    assert query["X-Amz-Algorithm"] == ["AWS4-HMAC-SHA256"]
    for bad in (0, 601):
        with pytest.raises(ValidationFailedError):
            storage.presigned_get_url("runs/x/final.mp4", expires_s=bad)
    with pytest.raises(ValidationFailedError):
        storage.presigned_get_url("../etc/passwd")


def test_sha256_file_streams_in_chunks(tmp_path: Path) -> None:
    data = b"0123456789" * 300_000  # ~3 MiB, several hash chunks
    path = tmp_path / "blob.bin"
    path.write_bytes(data)
    assert _sha256_file(path) == (hashlib.sha256(data).hexdigest(), len(data))


def _dead_storage() -> S3Storage:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    return S3Storage(make_settings(s3_endpoint_url=f"http://127.0.0.1:{port}"))


def test_unreachable_storage_raises_service_unavailable(tmp_path: Path) -> None:
    storage = _dead_storage()
    source = tmp_path / "f.bin"
    source.write_bytes(b"data")
    operations: list[Callable[[], object]] = [
        storage.check,
        lambda: storage.put_bytes("k/a", b"x", content_type="text/plain"),
        lambda: storage.put_file("k/a", source, content_type="text/plain"),
        lambda: storage.get_bytes("k/a"),
        lambda: storage.download_file("k/a", tmp_path / "out.bin"),
        lambda: storage.exists("k/a"),
        lambda: storage.delete("k/a"),
    ]
    for operation in operations:
        with pytest.raises(ServiceUnavailableError):
            operation()
