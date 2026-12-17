"""Channels and their profiles (spec §05 CRUD)."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Request, Response, status
from sqlalchemy import exists, select

from backend.core.errors import ConflictError, ValidationFailedError
from backend.db.audit import record_audit
from backend.db.models import Asset, Brief, Channel, ChannelProfile
from backend.workflows.edits import require_revision
from youagent_api.access import check_channel, my_channel_ids, owned_profile
from youagent_api.constants import API_PREFIX
from youagent_api.deps import (
    DbDep,
    IdempotencyKeyHeader,
    IfMatchDep,
    OwnerDep,
    SettingsDep,
    idempotent,
    set_etag,
)
from youagent_api.dto.channels import (
    ChannelCreate,
    ChannelOut,
    ChannelPatch,
    ProfileCreate,
    ProfileOut,
    ProfilePatch,
)
from youagent_api.pagination import CursorQuery, LimitQuery, Page, paginate
from youagent_api.routers._common import errors

router = APIRouter(prefix=API_PREFIX, tags=["channels"])


# ---------------------------------------------------------------------------- channels
@router.get(
    "/channels", response_model=Page[ChannelOut], responses=errors(422), summary="List channels"
)
def list_channels(
    auth: OwnerDep, db: DbDep, limit: LimitQuery = 20, cursor: CursorQuery = None
) -> Page[ChannelOut]:
    query = select(Channel).where(Channel.owner_id == auth.user.id)
    return paginate(
        db, query, Channel.id, limit=limit, cursor=cursor, convert=ChannelOut.model_validate
    )


@router.post(
    "/channels",
    response_model=ChannelOut,
    status_code=status.HTTP_201_CREATED,
    responses=errors(409, 422),
    summary="Create a channel (with a default profile)",
)
def create_channel(
    *,
    body: ChannelCreate,
    request_key: IdempotencyKeyHeader = None,
    auth: OwnerDep,
    db: DbDep,
    settings: SettingsDep,
    request: Request,
) -> Response | ChannelOut:
    slot = idempotent(
        request, db, auth, settings, key=request_key, body=body.model_dump(mode="json")
    )
    if slot.replay is not None:
        return slot.replay
    channel = Channel(owner_id=auth.user.id, name=body.name)
    db.add(channel)
    db.flush()
    db.add(ChannelProfile(channel_id=channel.id))
    record_audit(
        db,
        actor_id=auth.user.id,
        action="channel.created",
        target_type="channel",
        target_id=channel.id,
        summary=body.name,
    )
    db.flush()
    db.refresh(channel)
    out = ChannelOut.model_validate(channel)
    slot.complete(status.HTTP_201_CREATED, out.model_dump(mode="json"))
    db.commit()
    return out


@router.get(
    "/channels/{channel_id}",
    response_model=ChannelOut,
    responses=errors(404),
    summary="Get a channel",
)
def get_channel(channel_id: uuid.UUID, auth: OwnerDep, db: DbDep) -> ChannelOut:
    return ChannelOut.model_validate(check_channel(db, channel_id, auth.user.id))


@router.patch(
    "/channels/{channel_id}",
    response_model=ChannelOut,
    responses=errors(404, 422),
    summary="Rename a channel or allow non-private uploads",
)
def patch_channel(
    channel_id: uuid.UUID, body: ChannelPatch, auth: OwnerDep, db: DbDep
) -> ChannelOut:
    channel = check_channel(db, channel_id, auth.user.id)
    changes = body.model_dump(exclude_none=True)
    if not changes:
        raise ValidationFailedError("Nothing to change.")
    for field, value in changes.items():
        setattr(channel, field, value)
    record_audit(
        db,
        actor_id=auth.user.id,
        action="channel.updated",
        target_type="channel",
        target_id=channel.id,
        summary=", ".join(sorted(changes)),
    )
    db.commit()
    db.refresh(channel)
    return ChannelOut.model_validate(channel)


@router.delete(
    "/channels/{channel_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=errors(404, 409),
    summary="Delete a channel with no history",
)
def delete_channel(channel_id: uuid.UUID, auth: OwnerDep, db: DbDep) -> Response:
    channel = check_channel(db, channel_id, auth.user.id)
    history = exists().where(Brief.channel_id == channel.id)
    media = exists().where(Asset.channel_id == channel.id)
    if db.scalar(select(history | media)):
        raise ConflictError(
            "This channel has briefs and runs; their history is kept, so it cannot be deleted."
        )
    record_audit(
        db,
        actor_id=auth.user.id,
        action="channel.deleted",
        target_type="channel",
        target_id=channel.id,
        summary=channel.name,
    )
    db.delete(channel)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ---------------------------------------------------------------------------- profiles
def _profile_out(response: Response, profile: ChannelProfile) -> ProfileOut:
    set_etag(response, profile.revision)
    return ProfileOut.model_validate(profile)


@router.get(
    "/profiles",
    response_model=Page[ProfileOut],
    responses=errors(422),
    summary="List channel profiles",
)
def list_profiles(
    auth: OwnerDep,
    db: DbDep,
    channel_id: uuid.UUID | None = None,
    limit: LimitQuery = 20,
    cursor: CursorQuery = None,
) -> Page[ProfileOut]:
    query = select(ChannelProfile).where(
        ChannelProfile.channel_id.in_(my_channel_ids(auth.user.id))
    )
    if channel_id is not None:
        query = query.where(ChannelProfile.channel_id == channel_id)
    return paginate(
        db, query, ChannelProfile.id, limit=limit, cursor=cursor, convert=ProfileOut.model_validate
    )


@router.post(
    "/profiles",
    response_model=ProfileOut,
    status_code=status.HTTP_201_CREATED,
    responses=errors(404, 409, 422),
    summary="Create a profile for a channel",
)
def create_profile(
    *,
    body: ProfileCreate,
    response: Response,
    request: Request,
    request_key: IdempotencyKeyHeader = None,
    auth: OwnerDep,
    db: DbDep,
    settings: SettingsDep,
) -> Response | ProfileOut:
    slot = idempotent(
        request, db, auth, settings, key=request_key, body=body.model_dump(mode="json")
    )
    if slot.replay is not None:
        return slot.replay
    channel = check_channel(db, body.channel_id, auth.user.id)
    if db.scalar(select(exists().where(ChannelProfile.channel_id == channel.id))):
        raise ConflictError("This channel already has a profile; PATCH it instead.")
    values = body.model_dump(exclude_none=True, exclude={"channel_id"}, mode="json")
    profile = ChannelProfile(channel_id=channel.id, **values)
    db.add(profile)
    record_audit(
        db,
        actor_id=auth.user.id,
        action="profile.created",
        target_type="channel",
        target_id=channel.id,
    )
    db.flush()
    db.refresh(profile)
    out = _profile_out(response, profile)
    slot.complete(status.HTTP_201_CREATED, out.model_dump(mode="json"))
    db.commit()
    return out


@router.get(
    "/profiles/{profile_id}",
    response_model=ProfileOut,
    responses=errors(404),
    summary="Get a profile (ETag = revision)",
)
def get_profile(profile_id: uuid.UUID, response: Response, auth: OwnerDep, db: DbDep) -> ProfileOut:
    return _profile_out(response, owned_profile(db, profile_id, auth.user.id))


@router.patch(
    "/profiles/{profile_id}",
    response_model=ProfileOut,
    responses=errors(404, 409, 422, 428),
    summary="Edit a profile (If-Match)",
)
def patch_profile(
    *,
    profile_id: uuid.UUID,
    body: ProfilePatch,
    response: Response,
    if_match: IfMatchDep,
    auth: OwnerDep,
    db: DbDep,
) -> ProfileOut:
    profile = owned_profile(db, profile_id, auth.user.id)
    db.refresh(profile, with_for_update=True)
    require_revision(if_match, profile.revision, kind="profile")
    changes = body.model_dump(exclude_unset=True, mode="json")
    required = {
        "language",
        "visual_identity",
        "voice",
        "target_seconds",
        "frequency_per_day",
        "timezone",
        "prohibited_topics",
        "approval_policy",
        "monthly_budget_micro_usd",
        "per_run_budget_micro_usd",
    }
    nulls = sorted(k for k, v in changes.items() if v is None and k in required)
    if nulls:
        raise ValidationFailedError("These fields cannot be empty.", details={"fields": nulls})
    if not changes:
        raise ValidationFailedError("Nothing to change.")
    for field, value in changes.items():
        setattr(profile, field, value)
    profile.revision += 1
    record_audit(
        db,
        actor_id=auth.user.id,
        action="profile.updated",
        target_type="channel",
        target_id=profile.channel_id,
        summary=f"r{profile.revision}: {', '.join(sorted(changes))}",
    )
    db.commit()
    db.refresh(profile)
    return _profile_out(response, profile)


@router.delete(
    "/profiles/{profile_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=errors(404),
    summary="Delete a profile (the channel uses defaults)",
)
def delete_profile(profile_id: uuid.UUID, auth: OwnerDep, db: DbDep) -> Response:
    profile = owned_profile(db, profile_id, auth.user.id)
    record_audit(
        db,
        actor_id=auth.user.id,
        action="profile.deleted",
        target_type="channel",
        target_id=profile.channel_id,
    )
    db.delete(profile)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
