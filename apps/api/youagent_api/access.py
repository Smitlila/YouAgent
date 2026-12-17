"""Ownership checks for every resource (IDOR guard): 404 if missing, 403 if not yours.

Every row leads back to a channel, and every channel to its owner. Lists are filtered by
the caller's channels; single lookups go through `owned_*`.
"""

from __future__ import annotations

import uuid

from sqlalchemy import Select, select
from sqlalchemy.orm import Session

from backend.core.errors import ForbiddenError, NotFoundError
from backend.db.base import Model
from backend.db.models import (
    Asset,
    Brief,
    Channel,
    ChannelProfile,
    PublishMetadata,
    Render,
    Scene,
    Script,
    Storyboard,
    WorkflowRun,
)


def get_or_404[M: Model](db: Session, model: type[M], row_id: uuid.UUID, label: str) -> M:
    row = db.get(model, row_id)
    if row is None:
        raise NotFoundError(f"{label} not found.", details={"id": str(row_id)})
    return row


def check_channel(db: Session, channel_id: uuid.UUID, owner_id: uuid.UUID) -> Channel:
    channel = get_or_404(db, Channel, channel_id, "Channel")
    if channel.owner_id != owner_id:
        raise ForbiddenError("This belongs to another account.")
    return channel


def owned_run(db: Session, run_id: uuid.UUID, owner_id: uuid.UUID) -> WorkflowRun:
    run = get_or_404(db, WorkflowRun, run_id, "Run")
    check_channel(db, run.channel_id, owner_id)
    return run


def owned_in_run[R: (Script, Storyboard, PublishMetadata, Render)](
    db: Session, model: type[R], row_id: uuid.UUID, owner_id: uuid.UUID, label: str
) -> tuple[R, WorkflowRun]:
    row = get_or_404(db, model, row_id, label)
    return row, owned_run(db, row.run_id, owner_id)


def owned_scene(db: Session, scene_id: uuid.UUID, owner_id: uuid.UUID) -> Scene:
    scene = get_or_404(db, Scene, scene_id, "Scene")
    board = db.get_one(Storyboard, scene.storyboard_id)
    owned_run(db, board.run_id, owner_id)
    return scene


def owned_asset(db: Session, asset_id: uuid.UUID, owner_id: uuid.UUID) -> Asset:
    asset = get_or_404(db, Asset, asset_id, "Asset")
    check_channel(db, asset.channel_id, owner_id)
    return asset


def owned_brief(db: Session, brief_id: uuid.UUID, owner_id: uuid.UUID) -> Brief:
    brief = get_or_404(db, Brief, brief_id, "Brief")
    check_channel(db, brief.channel_id, owner_id)
    return brief


def owned_profile(db: Session, profile_id: uuid.UUID, owner_id: uuid.UUID) -> ChannelProfile:
    profile = get_or_404(db, ChannelProfile, profile_id, "Profile")
    check_channel(db, profile.channel_id, owner_id)
    return profile


def my_channel_ids(owner_id: uuid.UUID) -> Select[uuid.UUID]:
    return select(Channel.id).where(Channel.owner_id == owner_id)
