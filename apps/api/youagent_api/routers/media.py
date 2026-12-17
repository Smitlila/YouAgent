"""Assets, renders, render approval and publish jobs."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Request, Response, status
from sqlalchemy import select

from backend.db.models import Asset, Render, WorkflowRun
from backend.domain.enums import AssetKind, ProviderTier, RenderKind
from backend.publishing.approvals import ApprovalRequest, approve_render, request_publish
from backend.workflows.calls import object_key
from youagent_api.access import my_channel_ids, owned_asset, owned_in_run
from youagent_api.constants import API_PREFIX
from youagent_api.deps import (
    DbDep,
    IdempotencyKeyHeader,
    OwnerDep,
    SettingsDep,
    StateDep,
    idempotent,
)
from youagent_api.dto.media import (
    ApprovalOut,
    ApproveIn,
    AssetOut,
    PublishJobIn,
    RenderFiles,
    RenderOut,
)
from youagent_api.pagination import CursorQuery, LimitQuery, Page, paginate
from youagent_api.routers._common import commit, errors
from youagent_api.state import AppState

router = APIRouter(prefix=API_PREFIX, tags=["media"])


def presign(state: AppState, uri: str | None) -> str | None:
    if not uri:
        return None
    return state.storage.presigned_get_url(
        object_key(uri, state.storage.bucket), expires_s=state.settings.presigned_url_ttl_s
    )


def _asset_out(asset: Asset) -> AssetOut:
    out = AssetOut.model_validate(asset)
    out.is_mock = asset.tier == ProviderTier.MOCK.value
    return out


# ------------------------------------------------------------------------------ assets
@router.get(
    "/assets",
    response_model=Page[AssetOut],
    responses=errors(422),
    summary="Generated media, newest first",
)
def list_assets(
    *,
    auth: OwnerDep,
    db: DbDep,
    limit: LimitQuery = 20,
    cursor: CursorQuery = None,
    run_id: uuid.UUID | None = None,
    kind: AssetKind | None = None,
    channel_id: uuid.UUID | None = None,
) -> Page[AssetOut]:
    query = select(Asset).where(Asset.channel_id.in_(my_channel_ids(auth.user.id)))
    if run_id is not None:
        query = query.where(Asset.run_id == run_id)
    if kind is not None:
        query = query.where(Asset.kind == kind.value)
    if channel_id is not None:
        query = query.where(Asset.channel_id == channel_id)
    return paginate(db, query, Asset.id, limit=limit, cursor=cursor, convert=_asset_out)


@router.get(
    "/assets/{asset_id}",
    response_model=AssetOut,
    responses=errors(404),
    summary="One asset with a short-lived download URL",
)
def get_asset(asset_id: uuid.UUID, auth: OwnerDep, db: DbDep, state: StateDep) -> AssetOut:
    asset = owned_asset(db, asset_id, auth.user.id)
    out = _asset_out(asset)
    out.download_url = presign(state, asset.uri)
    return out


# ----------------------------------------------------------------------------- renders
def _render_out(render: Render, run: WorkflowRun | None) -> RenderOut:
    out = RenderOut.model_validate(render)
    out.is_current = (
        run is not None
        and render.kind == RenderKind.FINAL.value
        and (run.current_render_id == render.id)
    )
    return out


@router.get(
    "/renders",
    response_model=Page[RenderOut],
    responses=errors(422),
    summary="Rendered videos (final and preview), newest first",
)
def list_renders(
    *,
    auth: OwnerDep,
    db: DbDep,
    limit: LimitQuery = 20,
    cursor: CursorQuery = None,
    run_id: uuid.UUID | None = None,
    kind: RenderKind | None = None,
) -> Page[RenderOut]:
    query = (
        select(Render)
        .join(WorkflowRun, WorkflowRun.id == Render.run_id)
        .where(WorkflowRun.channel_id.in_(my_channel_ids(auth.user.id)))
    )
    if run_id is not None:
        query = query.where(Render.run_id == run_id)
    if kind is not None:
        query = query.where(Render.kind == kind.value)
    page = paginate(
        db, query, Render.id, limit=limit, cursor=cursor, convert=lambda r: _render_out(r, None)
    )
    current = {
        *db.scalars(
            select(WorkflowRun.current_render_id).where(
                WorkflowRun.current_render_id.in_([r.id for r in page.items])
            )
        )
    }
    for item in page.items:
        item.is_current = item.id in current
    return page


@router.get(
    "/renders/{render_id}",
    response_model=RenderOut,
    responses=errors(404),
    summary="One render with its QA report and short-lived file URLs",
)
def get_render(render_id: uuid.UUID, auth: OwnerDep, db: DbDep, state: StateDep) -> RenderOut:
    render, run = owned_in_run(db, Render, render_id, auth.user.id, "Render")
    out = _render_out(render, run)
    out.files = RenderFiles(
        video=presign(state, render.uri),
        manifest=presign(state, render.manifest_uri),
        captions_srt=presign(state, render.captions_uri),
        captions_vtt=presign(state, render.captions_vtt_uri),
        contact_sheet=presign(state, render.contact_sheet_uri),
    )
    return out


@router.post(
    "/renders/{render_id}/approve",
    response_model=ApprovalOut,
    status_code=status.HTTP_201_CREATED,
    responses=errors(404, 409, 422),
    summary="Approve this exact render + metadata (hash-bound) for publishing",
)
def approve(
    *,
    render_id: uuid.UUID,
    body: ApproveIn,
    request: Request,
    request_key: IdempotencyKeyHeader = None,
    auth: OwnerDep,
    db: DbDep,
    settings: SettingsDep,
    state: StateDep,
) -> Response | ApprovalOut:
    slot = idempotent(
        request, db, auth, settings, key=request_key, body=body.model_dump(mode="json")
    )
    if slot.replay is not None:
        return slot.replay
    owned_in_run(db, Render, render_id, auth.user.id, "Render")
    approval = approve_render(
        db,
        render_id,
        owner_id=auth.user.id,
        request=ApprovalRequest(
            render_sha256=body.render_sha256,
            metadata_sha256=body.metadata_sha256,
            scheduled_at=body.scheduled_at,
            privacy_status=body.privacy_status,
        ),
    )
    db.flush()
    db.refresh(approval)
    out = ApprovalOut.model_validate(approval)
    slot.complete(status.HTTP_201_CREATED, out.model_dump(mode="json"))
    commit(db, state)
    return out


# ------------------------------------------------------------------------ publish jobs
@router.post(
    "/publish-jobs",
    status_code=status.HTTP_202_ACCEPTED,
    responses=errors(404, 409, 422),
    summary="Publish an approved render (YouTube arrives in M6: refused for now)",
)
def create_publish_job(body: PublishJobIn, auth: OwnerDep, db: DbDep) -> None:
    """Re-checks the approval binding, then refuses: no channel can be connected before M6.

    No job row is created and nothing is uploaded.
    """
    request_publish(db, body.approval_id, owner_id=auth.user.id)
