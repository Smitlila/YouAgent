"""Scripts, storyboards, scenes and publish metadata: read, edit (If-Match), regenerate."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Request, Response
from sqlalchemy import select

from backend.db.models import PublishMetadata, Scene, Script, Storyboard
from backend.workflows import edits
from backend.workflows.edits import EditResult, SceneChange
from youagent_api.access import owned_in_run, owned_scene
from youagent_api.constants import API_PREFIX
from youagent_api.deps import (
    DbDep,
    IdempotencyKeyHeader,
    IfMatchDep,
    OwnerDep,
    SettingsDep,
    StateDep,
    WorkflowDep,
    idempotent,
    set_etag,
)
from youagent_api.dto.content import (
    EditOut,
    MetadataOut,
    MetadataPatch,
    SceneOut,
    ScriptOut,
    ScriptPatch,
    StoryboardOut,
    StoryboardPatch,
)
from youagent_api.routers._common import commit, errors

router = APIRouter(prefix=API_PREFIX, tags=["content"])
_EDIT_ERRORS = errors(404, 409, 422, 428)


def _edit_out(result: EditResult, response: Response) -> EditOut:
    set_etag(response, result.revision)
    return EditOut(
        run_id=result.run.id,
        status=result.status.value,
        revision_id=result.revision_id,
        revision=result.revision,
        approvals_invalidated=result.approvals_invalidated,
        spend_estimate_micro_usd=result.spend_estimate_micro_usd,
    )


# ----------------------------------------------------------------------------- scripts
@router.get(
    "/scripts/{script_id}",
    response_model=ScriptOut,
    responses=errors(404),
    summary="A script revision (ETag = revision)",
)
def get_script(script_id: uuid.UUID, response: Response, auth: OwnerDep, db: DbDep) -> ScriptOut:
    script, run = owned_in_run(db, Script, script_id, auth.user.id, "Script")
    set_etag(response, script.revision)
    out = ScriptOut.model_validate(script)
    out.is_current = run.current_script_id == script.id
    return out


@router.patch(
    "/scripts/{script_id}",
    response_model=EditOut,
    responses=_EDIT_ERRORS,
    summary="Edit the current script: new revision, re-plans from storyboarding",
)
def patch_script(
    *,
    script_id: uuid.UUID,
    body: ScriptPatch,
    response: Response,
    if_match: IfMatchDep,
    auth: OwnerDep,
    db: DbDep,
    state: StateDep,
) -> EditOut:
    owned_in_run(db, Script, script_id, auth.user.id, "Script")
    result = edits.edit_script(
        db,
        script_id,
        owner_id=auth.user.id,
        if_match=if_match,
        hook=body.hook,
        body=body.body,
        payoff=body.payoff,
    )
    out = _edit_out(result, response)
    commit(db, state)
    return out


# ------------------------------------------------------------------------- storyboards
def _storyboard_out(db: DbDep, board: Storyboard, current_id: uuid.UUID | None) -> StoryboardOut:
    scenes = db.scalars(
        select(Scene).where(Scene.storyboard_id == board.id).order_by(Scene.scene_index)
    ).all()
    return StoryboardOut(
        id=board.id,
        run_id=board.run_id,
        revision=board.revision,
        script_id=board.script_id,
        total_duration_ms=board.total_duration_ms,
        author=board.author,
        created_at=board.created_at,
        scenes=[SceneOut.model_validate(s) for s in scenes],
        is_current=current_id == board.id,
    )


@router.get(
    "/storyboards/{storyboard_id}",
    response_model=StoryboardOut,
    responses=errors(404),
    summary="A storyboard revision with its scenes (ETag = revision)",
)
def get_storyboard(
    storyboard_id: uuid.UUID, response: Response, auth: OwnerDep, db: DbDep
) -> StoryboardOut:
    board, run = owned_in_run(db, Storyboard, storyboard_id, auth.user.id, "Storyboard")
    set_etag(response, board.revision)
    return _storyboard_out(db, board, run.current_storyboard_id)


@router.patch(
    "/storyboards/{storyboard_id}",
    response_model=EditOut,
    responses=_EDIT_ERRORS,
    summary="Edit scenes: new revision; only changed scenes get new visuals",
)
def patch_storyboard(
    *,
    storyboard_id: uuid.UUID,
    body: StoryboardPatch,
    response: Response,
    if_match: IfMatchDep,
    auth: OwnerDep,
    db: DbDep,
    state: StateDep,
    workflow: WorkflowDep,
) -> EditOut:
    owned_in_run(db, Storyboard, storyboard_id, auth.user.id, "Storyboard")
    changes = [
        SceneChange(
            scene_id=scene.id,
            visual_prompt=scene.visual_prompt,
            asset_type=scene.asset_type,
            motion=scene.motion,
            transition=scene.transition,
            fields=frozenset(scene.model_fields_set - {"id"}),
        )
        for scene in body.scenes
    ]
    result = edits.edit_storyboard(
        db, workflow, storyboard_id, owner_id=auth.user.id, if_match=if_match, changes=changes
    )
    out = _edit_out(result, response)
    commit(db, state)
    return out


@router.post(
    "/scenes/{scene_id}/regenerate",
    response_model=EditOut,
    responses=_EDIT_ERRORS,
    summary="New visual for one scene (other scenes keep theirs)",
)
def regenerate_scene(
    *,
    scene_id: uuid.UUID,
    request: Request,
    response: Response,
    if_match: IfMatchDep,
    request_key: IdempotencyKeyHeader = None,
    auth: OwnerDep,
    db: DbDep,
    settings: SettingsDep,
    state: StateDep,
    workflow: WorkflowDep,
) -> Response | EditOut:
    slot = idempotent(request, db, auth, settings, key=request_key, body={"if_match": if_match})
    if slot.replay is not None:
        return slot.replay
    owned_scene(db, scene_id, auth.user.id)
    result = edits.regenerate_scene(
        db, workflow, scene_id, owner_id=auth.user.id, if_match=if_match
    )
    out = _edit_out(result, response)
    slot.complete(200, out.model_dump(mode="json"))
    commit(db, state)
    return out


# ---------------------------------------------------------------------------- metadata
@router.get(
    "/metadata/{metadata_id}",
    response_model=MetadataOut,
    responses=errors(404),
    summary="Publish metadata revision (ETag = revision)",
)
def get_metadata(
    metadata_id: uuid.UUID, response: Response, auth: OwnerDep, db: DbDep
) -> MetadataOut:
    row, run = owned_in_run(db, PublishMetadata, metadata_id, auth.user.id, "Metadata")
    set_etag(response, row.revision)
    out = MetadataOut.model_validate(row)
    out.is_current = run.current_metadata_id == row.id
    return out


@router.patch(
    "/metadata/{metadata_id}",
    response_model=EditOut,
    responses=_EDIT_ERRORS,
    summary="Edit title/description/tags: new revision, needs re-approval",
)
def patch_metadata(
    *,
    metadata_id: uuid.UUID,
    body: MetadataPatch,
    response: Response,
    if_match: IfMatchDep,
    auth: OwnerDep,
    db: DbDep,
    settings: SettingsDep,
    state: StateDep,
) -> EditOut:
    owned_in_run(db, PublishMetadata, metadata_id, auth.user.id, "Metadata")
    result = edits.edit_metadata(
        db,
        settings,
        metadata_id,
        owner_id=auth.user.id,
        if_match=if_match,
        changes=body.model_dump(exclude_unset=True),
    )
    out = _edit_out(result, response)
    commit(db, state)
    return out
