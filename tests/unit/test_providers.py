"""Provider configuration, tier gating (no silent fallback), the job runner and `proc`."""

from __future__ import annotations

import random
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import BaseModel

from backend.core.errors import ProviderDisabledError, ValidationFailedError
from backend.editing.proc import MediaToolError, MediaTools, run_tool
from backend.providers.base import (
    JobState,
    ProviderCategory,
    ProviderError,
    ProviderErrorKind,
    ProviderJob,
)
from backend.providers.config import ProvidersConfig, Timeouts, load_providers_config
from backend.providers.mock.common import AdapterContext
from backend.providers.registry import ProviderRegistry
from backend.providers.runner import backoff_delay, run_job, with_retries
from tests.conftest import make_settings

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config" / "providers.yaml"
TOOLS = MediaTools(ffmpeg="ffmpeg", timeout_s=5)


def config_data(**provider_patches: dict[str, Any]) -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load(CONFIG.read_text())
    for name, patch in provider_patches.items():
        data["providers"][name].update(patch)
    return data


PAID_IMAGE = {
    "tier": "paid", "key_env": "TEST_IMAGE_API_KEY",
    "pricing": {"components": [{"unit": "image", "rate_micro_usd": 40_000}]},
}  # fmt: skip


# ------------------------------------------------------------------ configuration
def test_the_shipped_config_is_all_mock_and_free() -> None:
    config = load_providers_config(CONFIG)
    assert config.budget.retry_margin_pct == 20
    for category in ProviderCategory:
        entry = config.providers[config.active[category]]
        assert entry.tier == "mock"
        assert entry.key_env is None
        assert all(c.rate_micro_usd == 0 for c in entry.pricing.components)


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda d: d.update(schema_version=2), "schema_version"),
        (lambda d: d["active"].pop("tts"), "no active provider"),
        (lambda d: d["active"].update(tts="nope"), "not defined"),
        (lambda d: d["active"].update(tts="mock-llm"), "not a tts provider"),
        (lambda d: d["providers"]["mock-image"].update(tier="paid"), "key_env"),
        (lambda d: d["providers"]["mock-image"].update(key_env="SOME_KEY"), "only paid"),
        (lambda d: d["providers"]["mock-image"].update(surprise=True), "Extra inputs"),
    ],
)
def test_invalid_configs_are_rejected(mutate: Any, message: str) -> None:
    data = config_data()
    mutate(data)
    with pytest.raises(ValueError, match=message):
        ProvidersConfig.model_validate(data)


def test_config_file_errors_are_reported_cleanly(tmp_path: Path) -> None:
    with pytest.raises(ValidationFailedError, match="Cannot read"):
        load_providers_config(tmp_path / "missing.yaml")
    bad = tmp_path / "bad.yaml"
    bad.write_text("active: [unclosed")
    with pytest.raises(ValidationFailedError, match="not valid YAML"):
        load_providers_config(bad)
    bad.write_text("schema_version: 1\n")
    with pytest.raises(ValidationFailedError, match="invalid") as raised:
        load_providers_config(bad)
    assert raised.value.details["errors"]
    bad.write_bytes(b"#" * (256 * 1024 + 1))
    with pytest.raises(ValidationFailedError, match="too large"):
        load_providers_config(bad)


def test_unknown_adapters_are_rejected() -> None:
    config = ProvidersConfig.model_validate(
        config_data(**{"mock-image": {"adapter": "acme.image"}})
    )
    with pytest.raises(ValidationFailedError, match="unknown adapter"):
        ProviderRegistry(config, live_mode=True, context=AdapterContext(media_tools=TOOLS))


# ------------------------------------------------------------------ tier gating
def registry(*, live_mode: bool, env: dict[str, str]) -> ProviderRegistry:
    config = ProvidersConfig.model_validate(config_data(**{"mock-image": PAID_IMAGE}))
    return ProviderRegistry(config, live_mode=live_mode,
                            context=AdapterContext(media_tools=TOOLS), env=env)  # fmt: skip


@pytest.mark.parametrize(
    ("live_mode", "env", "reason"),
    [
        (False, {"TEST_IMAGE_API_KEY": "k"}, "Live mode is off"),
        (True, {}, "TEST_IMAGE_API_KEY is not set"),
        (True, {"TEST_IMAGE_API_KEY": ""}, "TEST_IMAGE_API_KEY is not set"),
    ],
)
def test_paid_providers_are_disabled_without_live_mode_and_a_key(
    live_mode: bool, env: dict[str, str], reason: str
) -> None:
    reg = registry(live_mode=live_mode, env=env)
    status = reg.status(ProviderCategory.IMAGE)
    assert not status.enabled
    assert reason in (status.reason or "")
    # No silent fallback to a mock: the call is refused.
    with pytest.raises(ProviderDisabledError) as raised:
        reg.image()
    assert raised.value.details == {"category": "image", "provider": "mock-image"}
    # Other categories are unaffected.
    assert reg.llm().capabilities().tier == "mock"


def test_paid_provider_is_enabled_with_live_mode_and_a_key() -> None:
    reg = registry(live_mode=True, env={"TEST_IMAGE_API_KEY": "k"})
    assert reg.status(ProviderCategory.IMAGE).enabled
    assert len([reg.status(c) for c in ProviderCategory]) == len(ProviderCategory)
    # M2a ships no paid adapters; a mock adapter refuses to stand in for a paid entry.
    with pytest.raises(ValueError, match="only serve mock-tier"):
        reg.image()
    assert reg.llm() is reg.llm()  # adapters are cached


def test_registry_from_settings_uses_the_shipped_config() -> None:
    reg = ProviderRegistry.from_settings(make_settings(providers_config_path=CONFIG))
    assert all(s.enabled and s.tier == "mock" for s in [reg.status(c) for c in ProviderCategory])
    assert reg.pricing(ProviderCategory.LLM).components


# ---------------------------------------------------------------------- runner
class FakeAdapter:
    """Scripted provider: each operation pops its next outcome (a value or an error)."""

    name = "fake"

    def __init__(self, submits: list[Any], statuses: list[Any], fetches: list[Any]) -> None:
        self.script = {"submit": submits, "status": statuses, "fetch": fetches}
        self.calls = {"submit": 0, "status": 0, "fetch": 0}

    def _next(self, op: str) -> Any:
        self.calls[op] += 1
        outcome = self.script[op].pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    def submit(self, request: Any, *, idempotency_key: str) -> ProviderJob:
        return self._next("submit")  # type: ignore[no-any-return]

    def status(self, job: ProviderJob) -> ProviderJob:
        return self._next("status")  # type: ignore[no-any-return]

    def fetch_result(self, request: Any, job: ProviderJob, *, workdir: Path) -> Any:
        return self._next("fetch")


def job(state: JobState) -> ProviderJob:
    return ProviderJob(provider="fake", model="m", external_job_id="j-1", state=state)


def err(kind: ProviderErrorKind, retry_after: float | None = None) -> ProviderError:
    return ProviderError(kind, kind.value, provider="fake", retry_after_s=retry_after)


class Clock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds

    def monotonic(self) -> float:
        return self.now


class Request(BaseModel):
    pass


def run(adapter: FakeAdapter, clock: Clock, **kwargs: Any) -> Any:
    submitted: list[ProviderJob] = []
    result: Any = run_job(
        adapter, Request(), idempotency_key="k", workdir=Path("."),  # type: ignore[arg-type]
        timeouts=Timeouts(poll_interval_s=1, poll_timeout_s=10, max_attempts=3),
        on_submitted=submitted.append, sleep=clock.sleep, monotonic=clock.monotonic, **kwargs,
    )  # fmt: skip
    return result, submitted


def test_job_is_submitted_once_polled_and_fetched() -> None:
    adapter = FakeAdapter(
        submits=[job(JobState.RUNNING)],
        statuses=[err(ProviderErrorKind.TRANSIENT), job(JobState.RUNNING), job(JobState.SUCCEEDED)],
        fetches=[err(ProviderErrorKind.RATE_LIMITED, retry_after=7), "result"],
    )
    clock = Clock()
    result, submitted = run(adapter, clock)
    assert result == "result"
    assert [j.external_job_id for j in submitted] == ["j-1"]
    assert adapter.calls == {"submit": 1, "status": 3, "fetch": 2}
    assert 7 in clock.sleeps  # the provider's Retry-After is honoured


def test_a_redelivered_job_resumes_polling_instead_of_resubmitting() -> None:
    adapter = FakeAdapter([], [job(JobState.SUCCEEDED)], ["result"])
    result, submitted = run(adapter, Clock(), existing_job=job(JobState.RUNNING))
    assert result == "result"
    assert submitted == []
    assert adapter.calls["submit"] == 0


@pytest.mark.parametrize(
    "kind",
    [ProviderErrorKind.QUOTA, ProviderErrorKind.AUTH, ProviderErrorKind.POLICY,
     ProviderErrorKind.PERMANENT, ProviderErrorKind.UNKNOWN_OUTCOME],
)  # fmt: skip
def test_non_retryable_errors_are_not_retried(kind: ProviderErrorKind) -> None:
    adapter = FakeAdapter([err(kind)], [], [])
    with pytest.raises(ProviderError) as raised:
        run(adapter, Clock())
    assert raised.value.kind == kind
    assert adapter.calls["submit"] == 1


def test_retries_are_bounded() -> None:
    adapter = FakeAdapter([err(ProviderErrorKind.TRANSIENT)] * 3, [], [])
    with pytest.raises(ProviderError):
        run(adapter, Clock())
    assert adapter.calls["submit"] == 3


def test_a_job_that_never_finishes_has_an_unknown_outcome() -> None:
    adapter = FakeAdapter([job(JobState.RUNNING)], [job(JobState.RUNNING)] * 20, [])
    with pytest.raises(ProviderError) as raised:
        run(adapter, Clock())
    assert raised.value.kind == ProviderErrorKind.UNKNOWN_OUTCOME
    assert adapter.calls["fetch"] == 0


@pytest.mark.parametrize(
    ("state", "text"), [(JobState.FAILED, "job failed"), (JobState.CANCELED, "canceled")]
)
def test_failed_or_canceled_jobs_are_permanent_errors(state: JobState, text: str) -> None:
    adapter = FakeAdapter([job(state)], [], [])
    with pytest.raises(ProviderError, match=text) as raised:
        run(adapter, Clock())
    assert raised.value.kind == ProviderErrorKind.PERMANENT


def test_backoff_is_full_jitter_and_capped() -> None:
    rng = random.Random(1)
    assert all(0 <= backoff_delay(a, rng=rng) <= min(30, 2**a) for a in range(12))
    assert with_retries(lambda: 5, max_attempts=1, provider="p", operation="o") == 5


# ------------------------------------------------------------------------ proc
def test_only_allow_listed_programs_run() -> None:
    with pytest.raises(MediaToolError, match="not an allowed"):
        run_tool(TOOLS, ["/bin/sh", "-c", "echo hacked"])
    with pytest.raises(MediaToolError, match="not an allowed"):
        run_tool(TOOLS, [])
    with pytest.raises(MediaToolError, match="must be strings"):
        run_tool(TOOLS, ["ffmpeg", 1])  # type: ignore[list-item]


def test_tool_output_exit_status_and_timeout_are_handled() -> None:
    py = sys.executable
    tools = MediaTools(ffmpeg=py, timeout_s=5)
    result = run_tool(tools, [py, "-c", "import sys; print('ok'); sys.stderr.write('note')"])
    assert result.stdout.strip() == b"ok"
    assert result.stderr_tail == "note"
    with pytest.raises(MediaToolError, match="status 3") as raised:
        run_tool(tools, [py, "-c", "import sys; sys.stderr.write('bad input'); sys.exit(3)"])
    assert raised.value.returncode == 3
    assert "bad input" in str(raised.value)
    with pytest.raises(MediaToolError, match="timed out"):
        run_tool(tools, [py, "-c", "import time; time.sleep(5)"], timeout_s=0.3)
    missing = MediaTools(ffmpeg="/nonexistent/ffmpeg", timeout_s=5)
    with pytest.raises(MediaToolError, match="could not start"):
        run_tool(missing, ["/nonexistent/ffmpeg", "-version"])


def test_the_child_gets_a_minimal_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SOME_SECRET_TOKEN", "do-not-leak")
    py = sys.executable
    tools = MediaTools(ffmpeg=py, timeout_s=5)
    out = run_tool(tools, [py, "-c", "import os; print(sorted(os.environ))"]).stdout.decode()
    assert "SOME_SECRET_TOKEN" not in out
