from __future__ import annotations

import pytest

from backend.core.errors import ValidationFailedError
from backend.security import passwords, tokens
from backend.security.auth import normalize_email
from backend.security.redaction import REDACTED, is_sensitive_key, redact, redact_text

GOOD_PASSWORD = "correct horse battery staple"


def test_password_round_trip() -> None:
    hashed = passwords.hash_password(GOOD_PASSWORD)
    assert hashed.startswith("$argon2id$")
    assert passwords.verify_password(hashed, GOOD_PASSWORD)
    assert not passwords.verify_password(hashed, GOOD_PASSWORD + "!")
    assert not passwords.needs_rehash(hashed)


@pytest.mark.parametrize(
    "candidate", ["short", " leading-space-pass", "trailing-space-pass ", "x" * 1025]
)
def test_weak_or_malformed_passwords_are_rejected(candidate: str) -> None:
    with pytest.raises(ValidationFailedError):
        passwords.hash_password(candidate)


def test_verify_rejects_oversized_and_garbage_hashes() -> None:
    hashed = passwords.hash_password(GOOD_PASSWORD)
    assert not passwords.verify_password(hashed, "x" * 1025)
    assert not passwords.verify_password("not-a-hash", GOOD_PASSWORD)


def test_burn_verification_time_never_raises() -> None:
    passwords.burn_verification_time("anything")
    passwords.burn_verification_time("x" * 5000)


def test_tokens_are_random_and_compared_by_digest() -> None:
    first, second = tokens.new_token(), tokens.new_token()
    assert first != second
    assert len(first) >= 43
    digest = tokens.hash_token(first)
    assert len(digest) == 64
    assert tokens.token_matches(first, digest)
    assert not tokens.token_matches(second, digest)
    assert not tokens.token_matches(None, digest)
    assert not tokens.token_matches("", digest)
    assert not tokens.token_matches("x" * 257, digest)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("  Owner@Example.COM ", "owner@example.com"),
        ("a.b+c@sub.example.org", "a.b+c@sub.example.org"),
    ],
)
def test_normalize_email(raw: str, expected: str) -> None:
    assert normalize_email(raw) == expected


@pytest.mark.parametrize("raw", ["", "no-at-sign", "a@b", "a b@example.com", "x" * 250 + "@ex.com"])
def test_normalize_email_rejects_invalid(raw: str) -> None:
    with pytest.raises(ValidationFailedError):
        normalize_email(raw)


@pytest.mark.parametrize(
    "key",
    [
        "password",
        "db_password",
        "api_key",
        "X-Api-Key",
        "Authorization",
        "cookie",
        "secret",
        "access_token",
        "csrf_token",
        "private_key",
        "aws_access_key_id",
        "session_id",
        "tokens",
        "oauth_tokens",
        "refresh_tokens",
        "passphrase",
        "passwd",
    ],
)
def test_sensitive_keys(key: str) -> None:
    assert is_sensitive_key(key)


@pytest.mark.parametrize(
    "key",
    [
        "input_tokens",
        "output_tokens",
        "cache_read_input_tokens",
        "max_tokens",
        "token_count",
        "checks_passed",
        "bypass",
        "email",
        "run_id",
    ],
)
def test_non_sensitive_keys(key: str) -> None:
    assert not is_sensitive_key(key)


@pytest.mark.parametrize(
    "secret",
    [
        "Bearer abcdefghijklmnop",
        "sk-ant-api03-abcdefghijklmnop",
        "sk-abcdefghijklmnopqrstuvwxyz",
        "AKIAABCDEFGHIJKLMNOP",  # gitleaks:allow - synthetic value for the redaction test
        "AIzaSyA-abcdefghijklmnopqrstuvwxyz0123",
        "GK0123456789abcdef01234567",
        "ghp_abcdefghijklmnopqrstuvwxyz0123456789",
        "-----BEGIN PRIVATE KEY-----\nMIIabc\n-----END PRIVATE KEY-----",
        "postgresql+psycopg://user:hunter2@db:5432/x",
        "redis://:hunter2@redis:6379/0",
        "ya29.a0AfH6SMabcdefghijklmnopqrstuvwxyz",
        "1//0gabcdefghijklmnopqrstuvwxyz",
    ],
)
def test_secret_shaped_values_are_redacted(secret: str) -> None:
    redacted = redact_text(f"value={secret} end")
    assert REDACTED in redacted
    assert "hunter2" not in redacted
    assert "abcdefghijklmnop" not in redacted


def test_redact_walks_nested_structures() -> None:
    data = {
        "user": "owner",
        "nested": {"password": "pw", "list": ["Bearer abcdefghijkl", 3], "tuple": ("ok",)},
        "input_tokens": 120,
    }
    assert redact(data) == {
        "user": "owner",
        "nested": {"password": REDACTED, "list": [REDACTED, 3], "tuple": ("ok",)},
        "input_tokens": 120,
    }


def test_redact_depth_is_bounded() -> None:
    deep: dict[str, object] = {}
    cursor = deep
    for _ in range(20):
        child: dict[str, object] = {}
        cursor["k"] = child
        cursor = child
    flattened = str(redact(deep))
    assert REDACTED in flattened
