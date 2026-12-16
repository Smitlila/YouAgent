"""Vendor-neutral provider contracts (D-009).

Every category exposes the same lifecycle: `capabilities()`, `estimate_usage()` (billable
quantities; prices come from config, never from code), `submit()`, `status()`, `cancel()`
(where supported) and `fetch_result()`. Synchronous providers complete inside `submit()`
and report `SUCCEEDED` immediately; asynchronous ones (video generation) are polled.

Error contract (`ProviderError.kind`):
- `transient` / `rate_limited`: the request was **not** performed; safe to retry.
- `unknown_outcome`: it may have been performed (a timeout after sending a paid request).
  Never retried blindly: the run is blocked until the outcome is reconciled (spec §09).
- `quota`, `auth`, `policy`, `permanent`: not retried.

Requests and results are Pydantic models: everything crossing this boundary is validated.
Model output inside results is untrusted data and never selects commands, paths or URLs.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, Field

from backend.budget.pricing import PriceUnit
from backend.domain.enums import ProviderTier


class ProviderCategory(StrEnum):
    LLM = "llm"
    SEARCH = "search"
    IMAGE = "image"
    VIDEO = "video"
    TTS = "tts"
    TRANSCRIPTION = "transcription"


class ProviderErrorKind(StrEnum):
    TRANSIENT = "transient"
    RATE_LIMITED = "rate_limited"
    QUOTA = "quota"
    AUTH = "auth"
    POLICY = "policy"
    PERMANENT = "permanent"
    UNKNOWN_OUTCOME = "unknown_outcome"


RETRYABLE_KINDS = frozenset({ProviderErrorKind.TRANSIENT, ProviderErrorKind.RATE_LIMITED})


class ProviderError(Exception):
    """Normalized provider failure. Messages must never contain secrets or raw payloads."""

    def __init__(
        self,
        kind: ProviderErrorKind,
        message: str,
        *,
        provider: str,
        retry_after_s: float | None = None,
    ) -> None:
        super().__init__(message)
        self.kind = kind
        self.provider = provider
        self.message = message
        self.retry_after_s = retry_after_s

    @property
    def retryable(self) -> bool:
        return self.kind in RETRYABLE_KINDS


class JobState(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELED = "canceled"


TERMINAL_JOB_STATES = frozenset({JobState.SUCCEEDED, JobState.FAILED, JobState.CANCELED})


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ProviderJob(_Frozen):
    provider: str
    model: str
    external_job_id: str = Field(min_length=1, max_length=256)
    state: JobState
    error: str | None = None


class Capabilities(_Frozen):
    category: ProviderCategory
    provider: str
    model: str
    tier: ProviderTier
    asynchronous: bool = False
    supports_cancel: bool = False
    # Extra, category-specific facts (max durations, sizes, native word timestamps, ...).
    features: dict[str, Any] = Field(default_factory=dict)


class UsageReport(_Frozen):
    """Actual billable quantities of a finished call, used for reconciliation."""

    quantities: dict[PriceUnit, int] = Field(default_factory=dict)


# ----------------------------------------------------------------------------- LLM
class LLMRequest(_Frozen):
    task: str = Field(pattern=r"^[a-z_]+\.[a-z_]+$")
    system: str
    prompt: str
    output_schema: dict[str, Any]
    max_output_tokens: int = Field(default=4096, ge=1, le=64_000)
    # The same inputs as `prompt`, structured. Real adapters send only `system` + `prompt`;
    # the deterministic mock builds its output from these.
    context: dict[str, Any] = Field(default_factory=dict)


class LLMResult(_Frozen):
    text: str
    stop_reason: str
    usage: UsageReport


# -------------------------------------------------------------------------- search
class SearchRequest(_Frozen):
    query: str = Field(min_length=1, max_length=500)
    max_results: int = Field(default=5, ge=1, le=20)
    language: str = "en"


class SearchHit(_Frozen):
    url: str
    title: str
    publisher: str | None = None
    snippet: str
    content: str
    retrieved_at: datetime
    license_note: str | None = None


class SearchResult(_Frozen):
    hits: tuple[SearchHit, ...]
    usage: UsageReport


# --------------------------------------------------------------------------- media
class ImageRequest(_Frozen):
    prompt: str = Field(min_length=1, max_length=2000)
    width: int = Field(ge=64, le=4096)
    height: int = Field(ge=64, le=4096)
    seed: int = Field(ge=0)
    style: str | None = None
    caption: str | None = Field(default=None, max_length=200)


class VideoRequest(_Frozen):
    prompt: str = Field(min_length=1, max_length=2000)
    first_frame: Path
    duration_s: int = Field(ge=1, le=10)
    width: int = Field(ge=64, le=4096)
    height: int = Field(ge=64, le=4096)
    seed: int = Field(ge=0)
    motion: str | None = None


class WordTiming(_Frozen):
    text: str = Field(min_length=1)
    start_ms: int = Field(ge=0)
    end_ms: int = Field(ge=0)


class TTSRequest(_Frozen):
    text: str = Field(min_length=1, max_length=10_000)
    voice: str = "default"
    language: str = "en"


class MediaResult(_Frozen):
    path: Path
    mime_type: str
    width: int | None = None
    height: int | None = None
    duration_ms: int | None = None
    usage: UsageReport
    # Native word timestamps when the TTS provider returns them (D-010).
    word_timings: tuple[WordTiming, ...] | None = None


class AlignmentRequest(_Frozen):
    audio: Path
    transcript: str = Field(min_length=1)
    language: str = "en"


class AlignmentResult(_Frozen):
    words: tuple[WordTiming, ...]
    duration_ms: int = Field(ge=0)
    usage: UsageReport


# ------------------------------------------------------------------------ contract
class ProviderAdapter[RequestT: BaseModel, ResultT: BaseModel](Protocol):
    """What every provider adapter implements (variance is inferred: requests are
    contravariant, results covariant)."""

    @property
    def name(self) -> str: ...

    def capabilities(self) -> Capabilities: ...

    def estimate_usage(self, request: RequestT) -> UsageReport: ...

    def submit(self, request: RequestT, *, idempotency_key: str) -> ProviderJob: ...

    def status(self, job: ProviderJob) -> ProviderJob: ...

    def cancel(self, job: ProviderJob) -> ProviderJob: ...

    def fetch_result(self, request: RequestT, job: ProviderJob, *, workdir: Path) -> ResultT: ...
