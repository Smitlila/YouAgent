"""One behavioural contract for every `ObjectStorage` implementation.

The S3 adapter runs against responses recorded from Garage
(`tests/fixtures/storage/garage_responses.json`) through botocore's Stubber, so this suite
needs no running service; the live behaviour is covered by tests/integration/test_storage.py.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from datetime import datetime
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
from botocore.response import StreamingBody
from botocore.stub import ANY, Stubber

from backend.core.errors import NotFoundError, ValidationFailedError
from backend.providers.storage.base import ObjectStorage
from backend.providers.storage.memory import InMemoryStorage
from backend.providers.storage.s3 import S3Storage
from tests.conftest import make_settings

RECORDED: dict[str, Any] = json.loads(
    (Path(__file__).parents[1] / "fixtures" / "storage" / "garage_responses.json").read_text(),
    object_hook=lambda o: datetime.fromisoformat(o["__datetime__"]) if "__datetime__" in o else o,
)
KEY = "runs/contract/clip.txt"
DATA = b"contract"


class Harness:
    """Arranges each scenario; a no-op for the mock, recorded responses for S3."""

    def __init__(self, storage: ObjectStorage, stubber: Stubber | None) -> None:
        self.storage = storage
        self._stub = stubber

    def _ok(self, method: str, recorded: str, params: dict[str, Any], **extra: Any) -> None:
        if self._stub is not None:
            self._stub.add_response(method, {**RECORDED[recorded], **extra}, params)

    def _error(self, method: str, recorded: str, params: dict[str, Any]) -> None:
        if self._stub is not None:
            err = RECORDED[recorded]
            self._stub.add_client_error(
                method, err["code"], err["message"], err["status"], expected_params=params
            )

    def stored(self, data: bytes) -> None:
        """The object exists with `data` (put it for the mock, expect a put for S3)."""
        self.expect_put(data)
        self.storage.put_bytes(KEY, data, content_type="text/plain")

    def expect_put(self, data: bytes) -> None:
        self._ok(
            "put_object",
            "put_object",
            {
                "Bucket": "youagent-media",
                "Key": KEY,
                "Body": data,
                "ContentType": "text/plain",
                "Metadata": {"sha256": hashlib.sha256(data).hexdigest()},
            },
        )

    def expect_get(self, data: bytes) -> None:
        self._ok(
            "get_object",
            "get_object",
            {"Bucket": "youagent-media", "Key": KEY},
            Body=StreamingBody(BytesIO(data), len(data)),
            ContentLength=len(data),
        )

    def expect_get_missing(self) -> None:
        self._error("get_object", "get_object_missing", {"Bucket": "youagent-media", "Key": KEY})

    def expect_head(self) -> None:
        self._ok("head_object", "head_object", {"Bucket": "youagent-media", "Key": KEY})

    def expect_head_missing(self) -> None:
        self._error("head_object", "head_object_missing", {"Bucket": "youagent-media", "Key": KEY})

    def expect_delete(self, *, missing: bool = False) -> None:
        recorded = "delete_object_missing" if missing else "delete_object"
        self._ok("delete_object", recorded, {"Bucket": "youagent-media", "Key": KEY})

    def expect_check(self) -> None:
        self._ok("head_bucket", "head_bucket", {"Bucket": "youagent-media"})


@pytest.fixture(params=["memory", "s3-recorded"])
def harness(request: pytest.FixtureRequest) -> Iterator[Harness]:
    if request.param == "memory":
        yield Harness(InMemoryStorage("youagent-media"), None)
        return
    storage = S3Storage(make_settings())
    clients = [storage._client, storage._probe]
    stubbers = [Stubber(client) for client in clients]
    for stubber in stubbers:
        stubber.activate()
    data_stub = stubbers[0]
    probe_stub = stubbers[1]

    class S3Harness(Harness):
        def expect_check(self) -> None:
            probe_stub.add_response("head_bucket", RECORDED["head_bucket"], {"Bucket": ANY})

    yield S3Harness(storage, data_stub)
    for stubber in stubbers:
        stubber.assert_no_pending_responses()  # every recorded call was actually made
        stubber.deactivate()


def test_put_then_get_round_trips_with_sha256(harness: Harness) -> None:
    harness.expect_put(DATA)
    stored = harness.storage.put_bytes(KEY, DATA, content_type="text/plain")
    assert stored.key == KEY
    assert stored.size_bytes == len(DATA)
    assert stored.sha256 == hashlib.sha256(DATA).hexdigest()
    harness.expect_get(DATA)
    assert harness.storage.get_bytes(KEY) == DATA


def test_missing_object_raises_not_found(harness: Harness) -> None:
    harness.expect_get_missing()
    with pytest.raises(NotFoundError):
        harness.storage.get_bytes(KEY)


def test_exists_reports_presence(harness: Harness) -> None:
    harness.expect_head_missing()
    assert harness.storage.exists(KEY) is False
    harness.stored(DATA)
    harness.expect_head()
    assert harness.storage.exists(KEY) is True


def test_oversized_read_is_rejected(harness: Harness) -> None:
    harness.stored(DATA)
    harness.expect_get(DATA)
    with pytest.raises(ValidationFailedError, match="too large"):
        harness.storage.get_bytes(KEY, max_bytes=len(DATA) - 1)


def test_delete_is_idempotent(harness: Harness) -> None:
    harness.stored(DATA)
    harness.expect_delete()
    harness.storage.delete(KEY)
    harness.expect_delete(missing=True)
    harness.storage.delete(KEY)  # deleting a missing object succeeds
    harness.expect_head_missing()
    assert harness.storage.exists(KEY) is False


def test_health_check_passes(harness: Harness) -> None:
    harness.expect_check()
    harness.storage.check()


@pytest.mark.parametrize("bad_key", ["../escape", "/abs", "a//b", "dir/", ""])
def test_invalid_keys_are_rejected_before_any_call(harness: Harness, bad_key: str) -> None:
    for operation in (
        lambda: harness.storage.put_bytes(bad_key, DATA, content_type="text/plain"),
        lambda: harness.storage.get_bytes(bad_key),
        lambda: harness.storage.exists(bad_key),
        lambda: harness.storage.delete(bad_key),
        lambda: harness.storage.presigned_get_url(bad_key),
    ):
        with pytest.raises(ValidationFailedError):
            operation()


def test_presign_lifetime_is_bounded(harness: Harness) -> None:
    assert KEY in harness.storage.presigned_get_url(KEY, expires_s=60)
    for bad in (0, 901):
        with pytest.raises(ValidationFailedError):
            harness.storage.presigned_get_url(KEY, expires_s=bad)


def test_mock_put_file_and_download(tmp_path: Path) -> None:
    """File helpers of the mock (S3 multipart transfers are covered live in integration)."""
    storage = InMemoryStorage()
    source = tmp_path / "f.txt"
    source.write_bytes(DATA)
    stored = storage.put_file(KEY, source, content_type="text/plain")
    assert stored.sha256 == hashlib.sha256(DATA).hexdigest()
    target = tmp_path / "out.txt"
    storage.download_file(KEY, target)
    assert target.read_bytes() == DATA
    assert storage.presigned_get_url(KEY, expires_s=60) == f"mock://youagent-media/{KEY}?expires=60"
