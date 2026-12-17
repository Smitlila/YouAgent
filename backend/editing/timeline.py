"""The deterministic render plan (timeline) and the hash of everything that shapes a render.

A timeline is built from database facts only: scene timings re-derived from the actual
narration (D-011), the hash of every input asset, motion and transitions, the caption cues
and the audio settings. `input_sha256` is the SHA-256 of its canonical JSON: the same
inputs always give the same hash, so a render is produced once per exact set of inputs and
a changed scene, narration or setting always gives a new render.
"""

from __future__ import annotations

import hashlib
import json
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from backend.editing.audio import MUSIC_GAIN, MUSIC_MODEL
from backend.editing.captions import CAPTION_STYLE_VERSION, FRAME_HEIGHT, FRAME_WIDTH, CaptionCue

EDITOR_VERSION = "youagent-ffmpeg-editor/1"
TIMELINE_SCHEMA_VERSION = 1
FPS = 30
TRANSITION_MS = 400


class SceneSource(StrEnum):
    STILL = "still"
    CLIP = "clip"


class SceneMotion(StrEnum):
    STATIC = "static"
    ZOOM_IN = "zoom_in"
    ZOOM_OUT = "zoom_out"
    PAN_LEFT = "pan_left"
    PAN_RIGHT = "pan_right"


class SceneTransition(StrEnum):
    CUT = "cut"
    CROSSFADE = "crossfade"
    FADE_BLACK = "fade_black"


class TimelineScene(BaseModel):
    model_config = ConfigDict(frozen=True)

    index: int = Field(ge=0)
    scene_id: str
    start_ms: int = Field(ge=0)
    duration_ms: int = Field(gt=0)
    source: SceneSource
    asset_id: str
    asset_sha256: str
    motion: SceneMotion
    # The transition from the previous scene into this one (ignored for the first scene).
    transition_in: SceneTransition


class MusicSpec(BaseModel):
    """The procedural bed is a pure function of these values and the duration (D-043)."""

    model_config = ConfigDict(frozen=True)

    seed: int
    model: str = MUSIC_MODEL
    gain: float = MUSIC_GAIN


class LoudnessSpec(BaseModel):
    model_config = ConfigDict(frozen=True)

    integrated_lufs: float
    tolerance_lu: float
    true_peak_max_dbtp: float


class Timeline(BaseModel):
    model_config = ConfigDict(frozen=True)

    schema_version: int = TIMELINE_SCHEMA_VERSION
    editor_version: str = EDITOR_VERSION
    caption_style_version: int = CAPTION_STYLE_VERSION
    width: int = FRAME_WIDTH
    height: int = FRAME_HEIGHT
    fps: int = FPS
    duration_ms: int = Field(gt=0)
    scenes: tuple[TimelineScene, ...] = Field(min_length=1)
    cues: tuple[CaptionCue, ...]
    narration_sha256: str
    alignment_sha256: str
    music: MusicSpec | None
    loudness: LoudnessSpec
    x264_preset: str
    x264_crf: int
    # A persistent MOCK badge is burned in when any input came from a mock provider, so a
    # test render can never pass for real content, even outside the dashboard.
    mock_badge: bool = False

    def overlap_ms(self, index: int) -> int:
        """Transition length from scene `index` into scene `index + 1` (0 for a cut)."""
        if index + 1 >= len(self.scenes):
            return 0
        following = self.scenes[index + 1]
        if following.transition_in == SceneTransition.CUT:
            return 0
        current = self.scenes[index]
        return min(TRANSITION_MS, current.duration_ms // 3, following.duration_ms // 3)


def canonical_json(value: BaseModel) -> bytes:
    return json.dumps(
        value.model_dump(mode="json"), sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")


def input_sha256(timeline: Timeline) -> str:
    return hashlib.sha256(canonical_json(timeline)).hexdigest()


def frame_at(ms: int, fps: int = FPS) -> int:
    return round(ms * fps / 1000)
