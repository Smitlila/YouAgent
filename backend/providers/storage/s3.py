"""S3-compatible object storage adapter (Garage locally, any S3 remotely; D-021).

Keys are validated (no traversal, no absolute paths), uploads return a SHA-256
digest, and presigned GET URLs are short-lived and signed for the public
endpoint the browser will actually use.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import TYPE_CHECKING, BinaryIO

import boto3
from boto3.s3.transfer import TransferConfig
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from backend.core.errors import NotFoundError, ServiceUnavailableError, ValidationFailedError
from backend.core.settings import Settings
from backend.providers.storage.base import (
    DEFAULT_MAX_READ_BYTES,
    MiB,
    StoredObject,
    validate_key,
    validate_presign_lifetime,
)

if TYPE_CHECKING:
    from types_boto3_s3 import S3Client

# Garage requires multipart chunks to be a multiple of its block size (1 MiB default).
_TRANSFER = TransferConfig(multipart_threshold=8 * MiB, multipart_chunksize=8 * MiB)
_HASH_CHUNK = 1 * MiB


def _client(
    settings: Settings,
    endpoint: str,
    *,
    connect_timeout: int = 5,
    read_timeout: int = 60,
    max_attempts: int = 3,
) -> S3Client:
    config = Config(
        signature_version="s3v4",
        s3={"addressing_style": "path"},
        connect_timeout=connect_timeout,
        read_timeout=read_timeout,
        retries={"max_attempts": max_attempts, "mode": "standard"},
        # Only send/verify checksums when the operation requires them; flexible
        # checksums are not uniformly supported by S3-compatible servers.
        request_checksum_calculation="when_required",
        response_checksum_validation="when_required",
    )
    return boto3.client(
        "s3",
        endpoint_url=endpoint,
        region_name=settings.s3_region,
        aws_access_key_id=settings.s3_access_key_id.get_secret_value(),
        aws_secret_access_key=settings.s3_secret_access_key.get_secret_value(),
        config=config,
    )


class S3Storage:
    """`ObjectStorage` over any S3-compatible service (Garage locally)."""

    provider = "s3"

    def __init__(self, settings: Settings) -> None:
        self._bucket = settings.s3_bucket
        self._max_presign = settings.s3_presign_max_seconds
        self._client = _client(settings, settings.s3_endpoint_url)
        self._public = _client(settings, settings.s3_public_endpoint_url)
        # Readiness probes must answer quickly even if storage stalls: short timeouts and
        # no retries (a probe is retried by its caller), worst case about 5 seconds.
        self._probe = _client(
            settings, settings.s3_endpoint_url, connect_timeout=2, read_timeout=3, max_attempts=1
        )

    @property
    def bucket(self) -> str:
        return self._bucket

    def check(self) -> None:
        """Raise `ServiceUnavailableError` unless the bucket is reachable."""
        try:
            self._probe.head_bucket(Bucket=self._bucket)
        except (ClientError, BotoCoreError) as exc:
            raise ServiceUnavailableError("Object storage is unavailable.") from exc

    def put_bytes(self, key: str, data: bytes, *, content_type: str) -> StoredObject:
        validate_key(key)
        digest = hashlib.sha256(data).hexdigest()
        try:
            self._client.put_object(
                Bucket=self._bucket,
                Key=key,
                Body=data,
                ContentType=content_type,
                Metadata={"sha256": digest},
            )
        except (ClientError, BotoCoreError) as exc:
            raise ServiceUnavailableError("Object storage write failed.") from exc
        return StoredObject(key=key, size_bytes=len(data), sha256=digest)

    def put_file(self, key: str, path: Path, *, content_type: str) -> StoredObject:
        """Upload a local file (multipart above 8 MiB) and return its SHA-256."""
        validate_key(key)
        digest, size = _sha256_file(path)
        try:
            self._client.upload_file(
                str(path),
                self._bucket,
                key,
                Config=_TRANSFER,
                ExtraArgs={"ContentType": content_type, "Metadata": {"sha256": digest}},
            )
        except (ClientError, BotoCoreError) as exc:
            raise ServiceUnavailableError("Object storage upload failed.") from exc
        return StoredObject(key=key, size_bytes=size, sha256=digest)

    def get_bytes(self, key: str, *, max_bytes: int = DEFAULT_MAX_READ_BYTES) -> bytes:
        validate_key(key)
        try:
            response = self._client.get_object(Bucket=self._bucket, Key=key)
        except ClientError as exc:
            if _is_not_found(exc):
                raise NotFoundError("Stored object not found.") from exc
            raise ServiceUnavailableError("Object storage read failed.") from exc
        except BotoCoreError as exc:
            raise ServiceUnavailableError("Object storage read failed.") from exc
        body = response["Body"]
        try:
            if response["ContentLength"] > max_bytes:
                raise ValidationFailedError("Object is too large to load into memory.")
            # Bounded read: never trust the declared length alone.
            data = body.read(max_bytes + 1)
        except BotoCoreError as exc:
            raise ServiceUnavailableError("Object storage read failed.") from exc
        finally:
            body.close()
        if len(data) > max_bytes:
            raise ValidationFailedError("Object is too large to load into memory.")
        return data

    def download_file(self, key: str, destination: Path) -> None:
        validate_key(key)
        try:
            self._client.download_file(self._bucket, key, str(destination), Config=_TRANSFER)
        except ClientError as exc:
            if _is_not_found(exc):
                raise NotFoundError("Stored object not found.") from exc
            raise ServiceUnavailableError("Object storage download failed.") from exc
        except BotoCoreError as exc:
            raise ServiceUnavailableError("Object storage download failed.") from exc

    def exists(self, key: str) -> bool:
        validate_key(key)
        try:
            self._client.head_object(Bucket=self._bucket, Key=key)
        except ClientError as exc:
            if _is_not_found(exc):
                return False
            raise ServiceUnavailableError("Object storage check failed.") from exc
        except BotoCoreError as exc:
            raise ServiceUnavailableError("Object storage check failed.") from exc
        return True

    def delete(self, key: str) -> None:
        validate_key(key)
        try:
            self._client.delete_object(Bucket=self._bucket, Key=key)
        except (ClientError, BotoCoreError) as exc:
            raise ServiceUnavailableError("Object storage delete failed.") from exc

    def presigned_get_url(self, key: str, *, expires_s: int = 300) -> str:
        """Short-lived GET URL signed for the public endpoint (≤ configured maximum)."""
        validate_key(key)
        validate_presign_lifetime(expires_s, self._max_presign)
        return self._public.generate_presigned_url(
            "get_object", Params={"Bucket": self._bucket, "Key": key}, ExpiresIn=expires_s
        )


def _is_not_found(exc: ClientError) -> bool:
    code = str(exc.response.get("Error", {}).get("Code", ""))
    return code in {"404", "NoSuchKey", "NotFound"}


def _sha256_file(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        size = _feed(fh, digest)
    return digest.hexdigest(), size


def _feed(fh: BinaryIO, digest: hashlib._Hash) -> int:
    size = 0
    while chunk := fh.read(_HASH_CHUNK):
        digest.update(chunk)
        size += len(chunk)
    return size
