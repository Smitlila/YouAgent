"""Publishing metadata: validation and the canonical hash approvals bind to (D-044).

Limits follow YouTube's published constraints for video resources: a title of at most 100
characters, a description of at most 5000 bytes, tags of at most 500 characters in total,
and no angle brackets in the title or description. Control characters are rejected.

`metadata_sha256` hashes the canonical JSON (sorted keys, no whitespace, UTF-8) of the
content plus the channel it would be published to. Changing any byte of any field gives a
different hash, so an approval bound to the old hash no longer matches (spec §04).
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

METADATA_SCHEMA_VERSION: Literal[1] = 1
MAX_TITLE_CHARS = 100
MAX_DESCRIPTION_BYTES = 5000
MAX_TAGS_TOTAL_CHARS = 500
MAX_TAGS = 30
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_ANGLE = re.compile(r"[<>]")


def tags_length(tags: tuple[str, ...]) -> int:
    """YouTube counts commas between tags, and quotes around tags that contain spaces."""
    return sum(len(t) + (2 if " " in t else 0) for t in tags) + max(0, len(tags) - 1)


class PublishMetadataContent(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    schema_version: Literal[1] = METADATA_SCHEMA_VERSION
    title: str = Field(min_length=1, max_length=MAX_TITLE_CHARS)
    description: str = Field(default="", max_length=MAX_DESCRIPTION_BYTES)
    tags: tuple[str, ...] = Field(default=(), max_length=MAX_TAGS)
    language: str = Field(pattern=r"^[a-z]{2}(-[A-Z]{2})?$")
    contains_synthetic_media: bool = True

    @field_validator("title")
    @classmethod
    def _title(cls, value: str) -> str:
        if _CONTROL.search(value) or "\n" in value or "\r" in value:
            raise ValueError("the title cannot contain control characters or line breaks")
        if _ANGLE.search(value):
            raise ValueError("the title cannot contain < or >")
        return value

    @field_validator("description")
    @classmethod
    def _description(cls, value: str) -> str:
        if _CONTROL.search(value):
            raise ValueError("the description cannot contain control characters")
        if _ANGLE.search(value):
            raise ValueError("the description cannot contain < or >")
        if len(value.encode("utf-8")) > MAX_DESCRIPTION_BYTES:
            raise ValueError(f"the description is longer than {MAX_DESCRIPTION_BYTES} bytes")
        return value

    @field_validator("tags")
    @classmethod
    def _tags(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        cleaned = tuple(tag.strip() for tag in value)
        if any(not tag or _CONTROL.search(tag) or _ANGLE.search(tag) or "," in tag
               for tag in cleaned):  # fmt: skip
            raise ValueError("tags must be non-empty and cannot contain commas, < or >")
        if len({t.lower() for t in cleaned}) != len(cleaned):
            raise ValueError("tags must be unique")
        if tags_length(cleaned) > MAX_TAGS_TOTAL_CHARS:
            raise ValueError(f"tags are longer than {MAX_TAGS_TOTAL_CHARS} characters in total")
        return cleaned


def metadata_sha256(content: PublishMetadataContent, *, channel_id: uuid.UUID) -> str:
    payload = {"channel_id": str(channel_id), **content.model_dump(mode="json")}
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
