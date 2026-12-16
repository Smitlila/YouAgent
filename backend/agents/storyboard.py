"""Storyboard agent: split the narration into timed scenes with visuals and transitions.

Validation (deterministic, on untrusted model output):
- scene narrations, joined in order, must equal the script narration exactly;
- only asset types the pipeline can produce today are allowed (`motion_graphic` needs the
  Remotion renderer, M5), and generated-video scenes are capped by the budget policy;
- claim refs must be known.
Timings here are estimates from word counts; they are replaced by timings derived from
the actual narration after the voice-over exists (D-011).
"""

from __future__ import annotations

import re

from pydantic import BaseModel, ConfigDict

from backend.agents.base import UNTRUSTED_DATA_RULE, AgentTools, data_block
from backend.agents.schemas import Motion, StoryboardProposal, Transition
from backend.agents.script import ClaimRef
from backend.agents.structured import generate_structured, schema_of
from backend.domain.enums import SceneAssetType
from backend.providers.base import LLMRequest

SYSTEM = (
    "You are the storyboard agent of a YouTube Shorts studio. Split the narration into "
    "consecutive scenes of roughly 4-10 seconds. Every word of the narration must appear "
    "exactly once, in order. Give each scene a concrete visual prompt that keeps a "
    "consistent look, an asset type, a camera motion and a transition. " + UNTRUSTED_DATA_RULE
)
SUPPORTED_ASSET_TYPES = (SceneAssetType.ANIMATED_STILL, SceneAssetType.GENERATED_VIDEO)
GENERATED_VIDEO_SHARE = 0.4  # at most ~40 % of runtime as generated video (spec §08)
MAX_VIDEO_SCENE_SECONDS = 10
_SENTENCE = re.compile(r"(?<=[.!?])\s+")


class StoryboardInput(BaseModel):
    model_config = ConfigDict(frozen=True)

    narration: str
    claims: tuple[ClaimRef, ...]
    target_seconds: int
    style: str | None
    seed: int


class SceneDraft(BaseModel):
    model_config = ConfigDict(frozen=True)

    index: int
    narration: str
    visual_prompt: str
    asset_type: SceneAssetType
    motion: Motion
    transition: Transition
    claim_refs: tuple[str, ...]
    start_ms: int
    duration_ms: int


class StoryboardDraft(BaseModel):
    model_config = ConfigDict(frozen=True)

    visual_style: str
    scenes: tuple[SceneDraft, ...]

    @property
    def total_duration_ms(self) -> int:
        return sum(scene.duration_ms for scene in self.scenes)


def max_generated_video_scenes(target_seconds: int) -> int:
    return max(1, round(target_seconds * GENERATED_VIDEO_SHARE / MAX_VIDEO_SCENE_SECONDS))


def _squash(text: str) -> str:
    return " ".join(text.split())


def estimate_ms(words: int) -> int:
    return max(1000, round(words / 2.5 * 1000))


def plan_storyboard(tools: AgentTools, data: StoryboardInput) -> StoryboardDraft:
    max_videos = max_generated_video_scenes(data.target_seconds)
    allowed = {t.value for t in SUPPORTED_ASSET_TYPES}
    known = {c.ref for c in data.claims}
    narration = _squash(data.narration)
    request = LLMRequest(
        task="storyboard.plan",
        system=SYSTEM,
        prompt=(
            f"Target length: {data.target_seconds} seconds. Style: {data.style or 'not set'}.\n"
            f"Allowed asset types: {', '.join(sorted(allowed))}. "
            f"At most {max_videos} generated_video scene(s), each under "
            f"{MAX_VIDEO_SCENE_SECONDS} seconds.\n"
            + data_block("narration", narration)
            + "\n"
            + data_block("claims", [c.model_dump() for c in data.claims])
        ),
        output_schema=schema_of(StoryboardProposal),
        max_output_tokens=3000,
        context={
            "sentences": _SENTENCE.split(narration),
            "claims": [c.model_dump() for c in data.claims],
            "allowed_asset_types": sorted(allowed),
            "max_generated_video_scenes": max_videos,
            "max_video_scene_words": MAX_VIDEO_SCENE_SECONDS * 5 // 2 - 2,
            "target_seconds": data.target_seconds,
            "style": data.style,
            "seed": data.seed,
        },
    )

    def check(value: StoryboardProposal) -> list[str]:
        problems: list[str] = []
        joined = _squash(" ".join(scene.narration for scene in value.scenes))
        if joined != narration:
            problems.append("scene narrations joined in order must equal the narration exactly")
        videos = 0
        for i, scene in enumerate(value.scenes):
            if scene.asset_type.value not in allowed:
                problems.append(
                    f"scene {i + 1}: asset type {scene.asset_type.value!r} is not available"
                )
            if scene.asset_type == SceneAssetType.GENERATED_VIDEO:
                videos += 1
                if estimate_ms(len(scene.narration.split())) > MAX_VIDEO_SCENE_SECONDS * 1000:
                    problems.append(f"scene {i + 1}: a generated_video scene is too long")
            problems.extend(
                f"scene {i + 1}: unknown claim ref {ref!r}"
                for ref in scene.claim_refs
                if ref not in known
            )
        if videos > max_videos:
            problems.append(f"{videos} generated_video scenes; at most {max_videos} allowed")
        return problems

    proposal = generate_structured(tools.llm, request, StoryboardProposal, check=check)
    scenes: list[SceneDraft] = []
    cursor = 0
    for index, scene in enumerate(proposal.scenes):
        duration = estimate_ms(len(scene.narration.split()))
        scenes.append(
            SceneDraft(
                index=index,
                narration=_squash(scene.narration),
                visual_prompt=scene.visual_prompt,
                asset_type=scene.asset_type,
                motion=scene.motion,
                transition=scene.transition,
                claim_refs=tuple(dict.fromkeys(scene.claim_refs)),
                start_ms=cursor,
                duration_ms=duration,
            )
        )
        cursor += duration
    return StoryboardDraft(visual_style=proposal.visual_style, scenes=tuple(scenes))
