"""Secret redaction for logs and audit summaries (DECISIONS D-013).

Two layers: values under sensitive-looking keys are replaced entirely, and
string values are scanned for well-known credential shapes.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

REDACTED = "[REDACTED]"

_SENSITIVE_KEY = re.compile(
    r"(passw(or)?d|passwd|passphrase|secret|tokens?|authorization|cookie|api[_-]?key|"
    r"credential|session_id|private[_-]?key|access[_-]?key)",
    re.IGNORECASE,
)
# LLM usage counters contain "token" but are not secrets (and are needed for cost tracking).
_USAGE_COUNTER_KEY = re.compile(
    r"^((input|output|total|prompt|completion|reasoning|cached|cache_read_input|"
    r"cache_creation_input)_tokens|max_tokens|token_count)$",
    re.IGNORECASE,
)

_VALUE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{8,}"),
    re.compile(r"\bsk-ant-[A-Za-z0-9_-]{10,}"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{20,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{30,}"),
    re.compile(r"\bGK[0-9a-f]{24,64}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}"),
    re.compile(r"\bya29\.[0-9A-Za-z_-]{20,}"),  # Google OAuth access token
    re.compile(r"\b1//[0-9A-Za-z_-]{20,}"),  # Google OAuth refresh token
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"(?i)(postgres(ql)?(\+psycopg)?|redis)://[^:\s/]*:[^@\s]+@"),
)

_MAX_DEPTH = 8


def redact_text(value: str) -> str:
    for pattern in _VALUE_PATTERNS:
        value = pattern.sub(REDACTED, value)
    return value


def is_sensitive_key(key: str) -> bool:
    return bool(_SENSITIVE_KEY.search(key)) and not _USAGE_COUNTER_KEY.match(key)


def redact(value: Any, *, _depth: int = 0) -> Any:
    """Return a redacted copy of `value` (dicts, lists, tuples and strings are handled)."""
    if _depth > _MAX_DEPTH:
        return REDACTED
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, Mapping):
        return {
            k: (
                REDACTED
                if isinstance(k, str) and is_sensitive_key(k)
                else redact(v, _depth=_depth + 1)
            )
            for k, v in value.items()
        }
    if isinstance(value, list | tuple):
        return type(value)(redact(v, _depth=_depth + 1) for v in value)
    return value
