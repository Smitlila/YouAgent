"""Synthetic, speech-like narration with exactly known word timings (mock TTS + alignment).

Timing model: about 150 words per minute. Longer words take longer, and punctuation adds a
pause. The mock TTS renders a voiced tone burst per word (a fundamental plus harmonics with
a syllable-rate amplitude wobble) so the audio has speech-like loudness dynamics for the
loudness and ducking stages, and the mock aligner reproduces the same timings from the
transcript. Both use `word_timings`, so captions line up exactly in mock mode.
"""

from __future__ import annotations

import math
import wave
from array import array
from pathlib import Path

from backend.providers.base import WordTiming
from backend.providers.mock.common import stable_int

SAMPLE_RATE = 24_000
LEAD_IN_MS = 150
TAIL_MS = 400
_GAP_MS = 40
_COMMA_PAUSE_MS = 180
_STOP_PAUSE_MS = 320
_TABLE_SIZE = 4096
_PEAK = 0.32  # well below full scale; the editor normalizes loudness later


def split_words(text: str) -> list[str]:
    return text.split()


def _word_ms(word: str) -> int:
    letters = sum(ch.isalnum() for ch in word)
    return max(220, min(700, 180 + 28 * letters))


def word_timings(text: str) -> tuple[list[WordTiming], int]:
    """Word timings and the total duration (ms) for narrating `text`."""
    cursor = LEAD_IN_MS
    timings: list[WordTiming] = []
    for word in split_words(text):
        duration = _word_ms(word)
        timings.append(WordTiming(text=word, start_ms=cursor, end_ms=cursor + duration))
        cursor += duration + _GAP_MS
        if word[-1] in ",;:":
            cursor += _COMMA_PAUSE_MS
        elif word[-1] in ".!?":
            cursor += _STOP_PAUSE_MS
    return timings, cursor + TAIL_MS


def _wavetable() -> list[float]:
    table = []
    for i in range(_TABLE_SIZE):
        phase = 2 * math.pi * i / _TABLE_SIZE
        table.append(math.sin(phase) + 0.5 * math.sin(2 * phase) + 0.25 * math.sin(3 * phase))
    peak = max(abs(v) for v in table)
    return [v / peak for v in table]


def synthesize(text: str, destination: Path) -> tuple[list[WordTiming], int]:
    """Write a mono 16-bit WAV narrating `text`; returns (timings, duration_ms)."""
    timings, total_ms = word_timings(text)
    total_samples = SAMPLE_RATE * total_ms // 1000
    samples = array("h", bytes(2 * total_samples))
    table = _wavetable()
    for timing in timings:
        start = SAMPLE_RATE * timing.start_ms // 1000
        count = SAMPLE_RATE * (timing.end_ms - timing.start_ms) // 1000
        f0 = 110 + stable_int("f0", timing.text.lower()) % 50
        step = f0 * _TABLE_SIZE / SAMPLE_RATE
        syllables = max(1, sum(ch in "aeiouy" for ch in timing.text.lower()))
        wobble = syllables * math.pi / count
        attack = max(1, count // 10)
        phase = 0.0
        for n in range(count):
            envelope = min(1.0, n / attack, (count - n) / attack)
            envelope *= 0.6 + 0.4 * abs(math.sin(wobble * n))
            value = table[int(phase) & (_TABLE_SIZE - 1)] * envelope * _PEAK
            samples[start + n] = int(value * 32767)
            phase += step
    with wave.open(str(destination), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(SAMPLE_RATE)
        wav.writeframes(samples.tobytes())
    return timings, total_ms


def wav_duration_ms(path: Path) -> int:
    with wave.open(str(path), "rb") as wav:
        return wav.getnframes() * 1000 // wav.getframerate()
