"""Deterministic seeds for reproducible generation (mock outputs, image and clip seeds)."""

from __future__ import annotations

import hashlib


def stable_int(*parts: object) -> int:
    """A deterministic non-negative 64-bit integer derived from arbitrary parts."""
    digest = hashlib.sha256("\x1f".join(str(p) for p in parts).encode()).digest()
    return int.from_bytes(digest[:8], "big")
