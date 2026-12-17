"""M2b API helpers: cursors, If-Match parsing and idempotency fingerprints."""

from __future__ import annotations

import uuid

import pytest
from youagent_api.deps import etag, if_match_revision
from youagent_api.idempotency import fingerprint
from youagent_api.pagination import decode_cursor, encode_cursor

from backend.core.errors import ValidationFailedError


def test_cursor_round_trip_is_opaque() -> None:
    value = uuid.uuid4()
    cursor = encode_cursor(value)
    assert str(value) not in cursor
    assert "=" not in cursor
    assert decode_cursor(cursor) == value
    for bad in ("%%", "abc", ""):
        with pytest.raises(ValidationFailedError):
            decode_cursor(bad)


@pytest.mark.parametrize(
    ("header", "revision"),
    [(None, None), ('"r3"', 3), ("r3", 3), ('W/"r12"', 12), ("7", 7), (' "r1" ', 1)],
)
def test_if_match_accepts_revision_etags(header: str | None, revision: int | None) -> None:
    assert if_match_revision(header) == revision


@pytest.mark.parametrize("header", ["*", '"abc"', "r-1", "r1234567890", ""])
def test_if_match_rejects_anything_else(header: str) -> None:
    with pytest.raises(ValidationFailedError):
        if_match_revision(header)


def test_etag_format() -> None:
    assert etag(4) == '"r4"'


def test_fingerprint_depends_on_method_route_and_canonical_body() -> None:
    base = fingerprint("POST", "/a", {"x": 1, "y": [1, 2]})
    assert base == fingerprint("POST", "/a", {"y": [1, 2], "x": 1})  # key order is irrelevant
    assert base != fingerprint("POST", "/b", {"x": 1, "y": [1, 2]})
    assert base != fingerprint("PATCH", "/a", {"x": 1, "y": [1, 2]})
    assert base != fingerprint("POST", "/a", {"x": 2, "y": [1, 2]})
