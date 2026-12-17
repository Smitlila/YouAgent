"""Media agent: narration and visual requests per scene, and re-timing from alignment.

Re-timing (D-011): narration is generated once for the whole script, aligned to words, and
each scene then starts at the first spoken word of its narration. The script's words are
matched to the aligned words with a sequence matcher, so a real aligner that drops or
splits a word (M4) still produces monotonic timings; unmatched words are interpolated.
"""

from __future__ import annotations

import difflib
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from backend.agents.storyboard import MAX_VIDEO_SCENE_SECONDS
from backend.core.seeds import stable_int
from backend.domain.enums import SceneAssetType
from backend.providers.base import ImageRequest, TTSRequest, VideoRequest, WordTiming

FRAME_WIDTH = 1080
FRAME_HEIGHT = 1920
MIN_SCENE_MS = 500
MAX_CLIP_SECONDS = MAX_VIDEO_SCENE_SECONDS
# Requests built only to estimate cost never reach a provider; this path is never read.
PLACEHOLDER_FRAME = Path("estimate-only.png")
_TOKEN = re.compile(r"[^\w']+")


def _norm(word: str) -> str:
    return _TOKEN.sub("", word.lower())


@dataclass(frozen=True, slots=True)
class SceneTiming:
    start_ms: int
    duration_ms: int


def retime_scenes(
    scene_narrations: Sequence[str], words: Sequence[WordTiming], audio_duration_ms: int
) -> list[SceneTiming]:
    """Scene timings from aligned words. Durations sum to the narration's length."""
    if not scene_narrations:
        return []
    script_tokens: list[str] = []
    first_token: list[int] = []
    for narration in scene_narrations:
        first_token.append(len(script_tokens))
        script_tokens.extend(_norm(w) for w in narration.split())
    aligned = [_norm(w.text) for w in words]
    times: list[int | None] = [None] * len(script_tokens)
    matcher = difflib.SequenceMatcher(None, script_tokens, aligned, autojunk=False)
    for block in matcher.get_matching_blocks():
        for k in range(block.size):
            times[block.a + k] = words[block.b + k].start_ms
    known = [(i, t) for i, t in enumerate(times) if t is not None]
    total = len(script_tokens)
    for i in range(total):
        if times[i] is not None:
            continue
        before = next(((j, t) for j, t in reversed(known) if j < i), (-1, 0))
        after = next(((j, t) for j, t in known if j > i), (total, audio_duration_ms))
        span = after[0] - before[0]
        times[i] = before[1] + (after[1] - before[1]) * (i - before[0]) // span
    starts = [0] + [int(times[first_token[k]] or 0) for k in range(1, len(scene_narrations))]
    for k in range(1, len(starts)):
        starts[k] = max(starts[k], starts[k - 1] + MIN_SCENE_MS)
    end = max(audio_duration_ms, starts[-1] + MIN_SCENE_MS)
    bounds = [*starts, end]
    return [SceneTiming(bounds[k], bounds[k + 1] - bounds[k]) for k in range(len(starts))]


def narration_request(text: str, *, voice: str, language: str) -> TTSRequest:
    return TTSRequest(text=text, voice=voice, language=language)


def _seed(run_seed: int, scene_index: int, kind: str, variant: int) -> int:
    # Variant 0 keeps the original seed; each regeneration (variant >= 1) gets a new one.
    parts: tuple[object, ...] = (run_seed, scene_index, kind)
    if variant:
        parts = (*parts, variant)
    return stable_int(*parts) % (2**31)


def still_request(
    *, visual_prompt: str, style: str, run_seed: int, scene_index: int, caption: str,
    variant: int = 0,
) -> ImageRequest:  # fmt: skip
    return ImageRequest(
        prompt=f"{style}. {visual_prompt}"[:2000],
        width=FRAME_WIDTH,
        height=FRAME_HEIGHT,
        seed=_seed(run_seed, scene_index, "still", variant),
        style=style[:200],
        caption=caption[:200],
    )


def clip_request(
    *,
    visual_prompt: str,
    first_frame_path: Path,
    duration_ms: int,
    run_seed: int,
    scene_index: int,
    motion: str,
    variant: int = 0,
) -> VideoRequest:
    seconds = max(1, min(MAX_VIDEO_SCENE_SECONDS, -(-duration_ms // 1000)))
    return VideoRequest(
        prompt=visual_prompt[:2000],
        first_frame=first_frame_path,
        duration_s=seconds,
        width=FRAME_WIDTH,
        height=FRAME_HEIGHT,
        seed=_seed(run_seed, scene_index, "clip", variant),
        motion=motion,
    )


def needs_clip(asset_type: str) -> bool:
    return asset_type == SceneAssetType.GENERATED_VIDEO.value
