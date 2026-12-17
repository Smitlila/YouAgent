"""Scripts, storyboards, scenes and publish metadata (revisioned, If-Match on PATCH)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from backend.domain.enums import SceneAssetType
from youagent_api.schemas import StrictModel


class ScriptOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    run_id: uuid.UUID
    revision: int
    parent_revision: int | None
    hook: str
    body: str
    payoff: str
    claim_ids: list[uuid.UUID]
    est_seconds: float | None
    word_count: int | None
    language: str
    author: str
    created_at: datetime
    is_current: bool = False


class ScriptPatch(StrictModel):
    hook: str = Field(min_length=1, max_length=300)
    body: str = Field(min_length=1, max_length=3000)
    payoff: str = Field(min_length=1, max_length=300)


class SceneOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    scene_index: int
    start_ms: int
    duration_ms: int
    narration: str
    visual_prompt: str
    asset_type: str
    asset_id: uuid.UUID | None
    claim_ids: list[uuid.UUID]
    motion: str | None
    transition: str | None
    est_cost_micro_usd: int
    variant: int


class StoryboardOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    run_id: uuid.UUID
    revision: int
    script_id: uuid.UUID
    total_duration_ms: int | None
    author: str
    created_at: datetime
    scenes: list[SceneOut]
    is_current: bool = False


class ScenePatch(StrictModel):
    id: uuid.UUID
    visual_prompt: str | None = Field(default=None, min_length=3, max_length=600)
    asset_type: SceneAssetType | None = None
    motion: str | None = Field(default=None, min_length=1, max_length=200)
    transition: Literal["cut", "fade", "fadeblack"] | None = None


class StoryboardPatch(StrictModel):
    scenes: list[ScenePatch] = Field(min_length=1, max_length=40)


class EditOut(BaseModel):
    run_id: uuid.UUID
    status: str
    revision_id: uuid.UUID
    revision: int
    approvals_invalidated: int
    spend_estimate_micro_usd: int | None


class MetadataOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    run_id: uuid.UUID
    revision: int
    parent_revision: int | None
    script_id: uuid.UUID
    title: str
    description: str
    tags: list[str]
    language: str
    contains_synthetic_media: bool
    author: str
    sha256: str = Field(description="Bound by approvals (with the channel id).")
    created_at: datetime
    is_current: bool = False


class MetadataPatch(StrictModel):
    title: str | None = None
    description: str | None = None
    tags: list[str] | None = None
    language: str | None = None
    contains_synthetic_media: bool | None = None
