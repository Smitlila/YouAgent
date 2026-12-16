"""Mock TTS: synthetic speech-like WAV with exact native word timings."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from backend.budget.pricing import PriceUnit
from backend.providers.base import (
    MediaResult,
    ProviderCategory,
    ProviderJob,
    TTSRequest,
    UsageReport,
)
from backend.providers.mock import speech
from backend.providers.mock.common import MockAdapter


class MockTTS(MockAdapter):
    category = ProviderCategory.TTS

    def features(self) -> dict[str, Any]:
        # `native_word_timestamps: false` in the entry's options simulates a TTS provider
        # without word timings, so the separate alignment step is exercised.
        native = bool(self._entry.options.get("native_word_timestamps", True))
        return {"native_word_timestamps": native, "mime_type": "audio/wav"}

    def estimate_usage(self, request: TTSRequest) -> UsageReport:
        return UsageReport(quantities={PriceUnit.CHARACTER: len(request.text)})

    def submit(self, request: TTSRequest, *, idempotency_key: str) -> ProviderJob:
        return self.submit_job(idempotency_key)

    def fetch_result(self, request: TTSRequest, job: ProviderJob, *, workdir: Path) -> MediaResult:
        self.simulate_latency()
        path = workdir / "narration.wav"
        timings, duration_ms = speech.synthesize(request.text, path)
        return MediaResult(
            path=path,
            mime_type="audio/wav",
            duration_ms=duration_ms,
            usage=self.estimate_usage(request),
            word_timings=tuple(timings) if self.features()["native_word_timestamps"] else None,
        )
