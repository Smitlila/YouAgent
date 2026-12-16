"""Argon2id password hashing (D-012)."""

from __future__ import annotations

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from backend.core.errors import ValidationFailedError

MIN_PASSWORD_LENGTH = 12
MAX_PASSWORD_LENGTH = 1024  # bounds hashing cost for hostile inputs

_hasher = PasswordHasher()  # argon2id with library-recommended parameters
# Pre-computed hash used to equalize timing when an account does not exist.
_DUMMY_HASH = _hasher.hash("youagent-timing-equalizer-not-a-real-password")


def validate_new_password(password: str) -> None:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ValidationFailedError(
            f"Password must be at least {MIN_PASSWORD_LENGTH} characters long."
        )
    if len(password) > MAX_PASSWORD_LENGTH:
        raise ValidationFailedError(f"Password must be at most {MAX_PASSWORD_LENGTH} characters.")
    if password.strip() != password or not password.strip():
        raise ValidationFailedError("Password must not start or end with whitespace.")


def hash_password(password: str) -> str:
    validate_new_password(password)
    return _hasher.hash(password)


def rehash_password(password: str) -> str:
    """Re-hash an already verified password with current parameters (no policy check:
    a policy tightened later must never lock out an existing, correct password)."""
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    if len(password) > MAX_PASSWORD_LENGTH:
        return False
    try:
        return _hasher.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def burn_verification_time(password: str) -> None:
    """Spend the same time as a real verification (for unknown accounts)."""
    verify_password(_DUMMY_HASH, password[:MAX_PASSWORD_LENGTH])


def needs_rehash(password_hash: str) -> bool:
    return _hasher.check_needs_rehash(password_hash)
