"""Mock aligner: word timings from the known mock-TTS timing model, checked against the audio."""

from __future__ import annotations

import wave
from pathlib import Path

from backend.budget.pricing import PriceUnit
from backend.providers.base import (
    AlignmentRequest,
    AlignmentResult,
    ProviderCategory,
    ProviderError,
    ProviderErrorKind,
    ProviderJob,
    UsageReport,
)
from backend.providers.mock import speech
from backend.providers.mock.common import MockAdapter

_TOLERANCE_MS = 50


class MockTranscription(MockAdapter):
    category = ProviderCategory.TRANSCRIPTION

    def estimate_usage(self, request: AlignmentRequest) -> UsageReport:
        _, duration_ms = speech.word_timings(request.transcript)
        return UsageReport(quantities={PriceUnit.SECOND: -(-duration_ms // 1000)})

    def submit(self, request: AlignmentRequest, *, idempotency_key: str) -> ProviderJob:
        return self.submit_job(idempotency_key)

    def fetch_result(
        self, request: AlignmentRequest, job: ProviderJob, *, workdir: Path
    ) -> AlignmentResult:
        self.simulate_latency()
        try:
            audio_ms = speech.wav_duration_ms(request.audio)
        except (OSError, wave.Error, EOFError) as exc:
            raise ProviderError(
                ProviderErrorKind.PERMANENT, "audio is not a readable WAV file", provider=self.name
            ) from exc
        words, expected_ms = speech.word_timings(request.transcript)
        if abs(audio_ms - expected_ms) > _TOLERANCE_MS:
            # Only mock-TTS audio has known timings; anything else cannot be aligned here.
            raise ProviderError(
                ProviderErrorKind.PERMANENT,
                "audio does not match the transcript (the mock aligner only aligns mock TTS)",
                provider=self.name,
            )
        return AlignmentResult(
            words=tuple(words),
            duration_ms=audio_ms,
            usage=UsageReport(quantities={PriceUnit.SECOND: -(-audio_ms // 1000)}),
        )
