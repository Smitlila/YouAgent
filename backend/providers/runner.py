"""Drive one provider job to completion: submit → persist job ID → poll → fetch (D-008).

- Retries use bounded exponential backoff with full jitter, and only for `transient` and
  `rate_limited` errors (which by contract mean "not performed").
- `on_submitted` runs right after submission, before any polling, so the caller can
  persist the external job ID. A redelivered task then resumes polling that job
  (`existing_job`) instead of submitting (and paying) twice.
- A poll that outlives `poll_timeout_s` becomes `unknown_outcome`: the job may still finish
  and be billed, so it is reconciled, never blindly resubmitted.
"""

from __future__ import annotations

import random
import time
from collections.abc import Callable
from functools import partial
from pathlib import Path

from pydantic import BaseModel

from backend.core.logging import get_logger
from backend.providers.base import (
    TERMINAL_JOB_STATES,
    JobState,
    ProviderAdapter,
    ProviderError,
    ProviderErrorKind,
    ProviderJob,
)
from backend.providers.config import Timeouts

log = get_logger(__name__)

_BASE_DELAY_S = 1.0
_MAX_DELAY_S = 30.0


def backoff_delay(attempt: int, *, rng: random.Random | None = None) -> float:
    """Full-jitter exponential backoff: uniform(0, min(cap, base * 2**attempt))."""
    ceiling = min(_MAX_DELAY_S, _BASE_DELAY_S * 2**attempt)
    return (rng or random).uniform(0, ceiling)


def with_retries[T](
    call: Callable[[], T],
    *,
    max_attempts: int,
    provider: str,
    operation: str,
    sleep: Callable[[float], None] = time.sleep,
) -> T:
    for attempt in range(max_attempts):
        try:
            return call()
        except ProviderError as exc:
            if not exc.retryable or attempt + 1 >= max_attempts:
                raise
            delay = max(backoff_delay(attempt), exc.retry_after_s or 0.0)
            log.warning(
                "provider_retry",
                provider=provider,
                operation=operation,
                kind=exc.kind.value,
                attempt=attempt + 1,
                delay_s=round(delay, 2),
            )
            sleep(delay)
    raise AssertionError("unreachable")  # pragma: no cover


def run_job[RequestT: BaseModel, ResultT: BaseModel](
    adapter: ProviderAdapter[RequestT, ResultT],
    request: RequestT,
    *,
    idempotency_key: str,
    workdir: Path,
    timeouts: Timeouts,
    on_submitted: Callable[[ProviderJob], None],
    existing_job: ProviderJob | None = None,
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
) -> ResultT:
    name = adapter.name
    retries = timeouts.max_attempts
    if existing_job is None:
        job = with_retries(
            lambda: adapter.submit(request, idempotency_key=idempotency_key),
            max_attempts=retries, provider=name, operation="submit", sleep=sleep,
        )  # fmt: skip
        on_submitted(job)
    else:
        job = existing_job
    deadline = monotonic() + timeouts.poll_timeout_s
    while job.state not in TERMINAL_JOB_STATES:
        if monotonic() >= deadline:
            raise ProviderError(
                ProviderErrorKind.UNKNOWN_OUTCOME,
                f"job {job.external_job_id} did not finish within {timeouts.poll_timeout_s:.0f}s",
                provider=name,
            )
        sleep(timeouts.poll_interval_s)
        job = with_retries(
            partial(adapter.status, job),
            max_attempts=retries, provider=name, operation="status", sleep=sleep,
        )  # fmt: skip
    if job.state == JobState.FAILED:
        raise ProviderError(
            ProviderErrorKind.PERMANENT,
            f"job failed: {job.error or 'no reason given'}",
            provider=name,
        )
    if job.state == JobState.CANCELED:
        raise ProviderError(ProviderErrorKind.PERMANENT, "job was canceled", provider=name)
    finished = job
    return with_retries(
        lambda: adapter.fetch_result(request, finished, workdir=workdir),
        max_attempts=retries, provider=name, operation="fetch", sleep=sleep,
    )  # fmt: skip
