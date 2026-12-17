"""Structured outputs the agents request from the LLM (untrusted data, validated strictly).

The LLM refers to sources, claims and search hits by short refs (`s1`, `c2`, `h3`) that the
agent assigned. It never sees or returns database IDs, URLs to fetch, file paths or
commands. Refs are mapped back by agent code; an unknown ref is a validation error that
triggers a bounded repair (D-009, ARCHITECTURE §8).
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from backend.domain.enums import SceneAssetType

REF_PATTERN = r"^[a-z][0-9]{1,3}$"


class _LLMOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class Motion(StrEnum):
    STATIC = "static"
    ZOOM_IN = "zoom_in"
    ZOOM_OUT = "zoom_out"
    PAN_LEFT = "pan_left"
    PAN_RIGHT = "pan_right"


class Transition(StrEnum):
    CUT = "cut"
    CROSSFADE = "crossfade"
    FADE_BLACK = "fade_black"


class TopicProposal(_LLMOutput):
    title: str = Field(min_length=3, max_length=200)
    rationale: str = Field(min_length=3, max_length=600)
    relevance: float = Field(ge=0, le=1)
    freshness: float = Field(ge=0, le=1)
    evidence: float = Field(ge=0, le=1)
    hit_refs: list[str] = Field(min_length=1, max_length=10)


class TopicProposals(_LLMOutput):
    topics: list[TopicProposal] = Field(min_length=1, max_length=10)


class ClaimProposal(_LLMOutput):
    text: str = Field(min_length=5, max_length=500)
    source_ref: str = Field(pattern=REF_PATTERN)
    evidence_quote: str = Field(min_length=5, max_length=500)
    confidence: float = Field(ge=0, le=1)


class ClaimProposals(_LLMOutput):
    claims: list[ClaimProposal] = Field(min_length=1, max_length=30)


class ScriptProposal(_LLMOutput):
    hook: str = Field(min_length=3, max_length=300)
    body: str = Field(min_length=10, max_length=3000)
    payoff: str = Field(min_length=3, max_length=300)
    claim_refs: list[str] = Field(min_length=1, max_length=30)


class SceneProposal(_LLMOutput):
    narration: str = Field(min_length=1, max_length=800)
    visual_prompt: str = Field(min_length=3, max_length=600)
    asset_type: SceneAssetType
    motion: Motion
    transition: Transition
    claim_refs: list[str] = Field(default_factory=list, max_length=10)


class StoryboardProposal(_LLMOutput):
    visual_style: str = Field(min_length=3, max_length=200)
    scenes: list[SceneProposal] = Field(min_length=2, max_length=20)


class MetadataProposal(_LLMOutput):
    """Title, description and tags proposed by the QA/SEO agent (validated again in code)."""

    title: str = Field(min_length=10, max_length=90)
    description: str = Field(min_length=20, max_length=1500)
    tags: list[str] = Field(min_length=1, max_length=12)
