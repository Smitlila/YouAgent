"""Opaque random tokens; only their SHA-256 digests are persisted."""

from __future__ import annotations

import hashlib
import hmac
import secrets

TOKEN_BYTES = 32


def new_token() -> str:
    return secrets.token_urlsafe(TOKEN_BYTES)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def token_matches(token: str | None, expected_hash: str) -> bool:
    """Constant-time comparison of a presented token against a stored digest."""
    if not token or len(token) > 256:
        return False
    return hmac.compare_digest(hash_token(token), expected_hash)
