"""Owner edits: new immutable revisions, approval invalidation and pipeline re-entry.

Every edit (D-006, ARCHITECTURE §5):
- requires `If-Match` with the revision the owner edited; a different current revision is
  `stale_revision` (409), and editing a revision that is no longer current is too;
- creates a new revision row (author `owner`) and points the run at it;
- invalidates any active approval and resets the spend decision;
- moves the run back to the earliest affected stage:
  script → `storyboarding`; storyboard or scene → `generating` (only the changed scenes get
  new visuals), or `awaiting_spend_approval` when their quoted cost is above the
  auto-approve threshold (D-045); metadata → `awaiting_publish_approval` with no re-render.

Edits are allowed once a run has a render (`awaiting_publish_approval`, `approved`,
`scheduled`), and script and storyboard edits also after it `failed` or was `blocked`
(that is how a quality failure is fixed). Never while a worker is processing the run, and
never once uploading has started.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.agents.base import prohibited_matches, words_for_seconds
from backend.agents.script import full_narration
from backend.agents.storyboard import SUPPORTED_ASSET_TYPES, max_generated_video_scenes
from backend.core.clock import utcnow
from backend.core.errors import (
    ConflictError,
    NotFoundError,
    PreconditionRequiredError,
    StaleRevisionError,
    ValidationFailedError,
)
from backend.core.settings import Settings
from backend.db.audit import record_audit
from backend.db.models import (
    Asset,
    Brief,
    ChannelProfile,
    PublishMetadata,
    Scene,
    Script,
    Storyboard,
    WorkflowRun,
)
from backend.domain.brief import ApprovalPolicy
from backend.domain.enums import (
    AssetStatus,
    ContentAuthor,
    RunStatus,
    RunStopReason,
    SceneAssetType,
)
from backend.domain.metadata import PublishMetadataContent, metadata_sha256
from backend.publishing.approvals import invalidate_run_approvals, owned_channel
from backend.workers.outbox import add_outbox_event
from backend.workflows import production
from backend.workflows.context import WorkflowContext
from backend.workflows.events import RunEventType, append_run_event
from backend.workflows.nodes import generation_estimate, scene_estimate
from backend.workflows.runs import get_run, transition_run
from backend.workflows.state_machine import PROCESSING

AFTER_RENDER = frozenset(
    {RunStatus.AWAITING_PUBLISH_APPROVAL, RunStatus.APPROVED, RunStatus.SCHEDULED}
)
RECOVERABLE = frozenset({RunStatus.FAILED, RunStatus.BLOCKED})
_MAX_HOOK, _MAX_BODY, _MAX_PAYOFF = 300, 3000, 300


@dataclass(frozen=True, slots=True)
class EditResult:
    run: WorkflowRun
    revision_id: uuid.UUID
    revision: int
    status: RunStatus
    approvals_invalidated: int
    spend_estimate_micro_usd: int | None = None


@dataclass(frozen=True, slots=True)
class SceneChange:
    scene_id: uuid.UUID
    visual_prompt: str | None = None
    asset_type: SceneAssetType | None = None
    motion: str | None = None
    transition: str | None = None
    fields: frozenset[str] = field(default_factory=frozenset)


# ---------------------------------------------------------------------------- helpers
def _editable_run(
    session: Session, run_id: uuid.UUID, owner_id: uuid.UUID, *, allow_recoverable: bool
) -> WorkflowRun:
    run = get_run(session, run_id, for_update=True)
    owned_channel(session, run.channel_id, owner_id)
    status = RunStatus(run.status)
    if status in AFTER_RENDER:
        return run
    if allow_recoverable and status in RECOVERABLE:
        if run.error_code == RunStopReason.AMBIGUOUS_PAID_OUTCOME.value:
            raise ConflictError(
                "This run has a paid call with an unknown outcome; it must be reconciled "
                "before anything else happens (paid providers arrive in M4)."
            )
        return run
    raise ConflictError(
        "This run cannot be edited now: edits are possible once it has a render"
        + (" or after it failed or was blocked." if allow_recoverable else "."),
        details={"status": run.status},
    )


def require_revision(if_match: int | None, current: int, *, kind: str) -> None:
    if if_match is None:
        raise PreconditionRequiredError(
            f"Send If-Match with the {kind} revision you edited.",
            details={"current_revision": current},
        )
    if if_match != current:
        raise StaleRevisionError(
            f"The {kind} changed since you loaded it (revision {current} is current).",
            details={"current_revision": current, "if_match": if_match},
        )


def _reenter(
    session: Session, run: WorkflowRun, target: RunStatus, *, reason: str,
    estimate: int | None = None,
) -> int:  # fmt: skip
    """Invalidate approvals, reset the spend decision and move the run to `target`."""
    invalidated = invalidate_run_approvals(session, run.id, reason=reason)
    recoverable = RunStatus(run.status) in RECOVERABLE
    run.spend_decision = None
    run.spend_decided_at = None
    run.spend_decided_by_id = None
    if estimate is not None:
        run.spend_estimate_micro_usd = estimate
    if recoverable:
        run.last_retry_at = utcnow()  # a fresh allowance of step attempts
    session.flush()
    if RunStatus(run.status) != target:
        transition_run(session, run.id, target)
    if target == RunStatus.AWAITING_SPEND_APPROVAL:
        append_run_event(session, run.id, RunEventType.SPEND_APPROVAL_REQUIRED,
                         {"estimate_micro_usd": estimate})  # fmt: skip
    if target in PROCESSING:
        add_outbox_event(session, "workflow.advance", {"run_id": str(run.id)})
    return invalidated


def _approval_policy(session: Session, run: WorkflowRun) -> ApprovalPolicy:
    brief = session.get_one(Brief, run.brief_id)
    return ApprovalPolicy.model_validate(brief.approval_policy or {})


def _prohibited(session: Session, run: WorkflowRun) -> list[str]:
    profile = session.scalar(
        select(ChannelProfile).where(ChannelProfile.channel_id == run.channel_id)
    )
    return list(profile.prohibited_topics) if profile else []


# ----------------------------------------------------------------------------- script
def edit_script(
    session: Session, script_id: uuid.UUID, *, owner_id: uuid.UUID, if_match: int | None,
    hook: str, body: str, payoff: str,
) -> EditResult:  # fmt: skip
    script = session.get(Script, script_id)
    if script is None:
        raise NotFoundError("Script not found.", details={"script_id": str(script_id)})
    run = _editable_run(session, script.run_id, owner_id, allow_recoverable=True)
    if run.current_script_id != script.id:
        raise StaleRevisionError(
            "This is not the current script revision.",
            details={"current_script_id": str(run.current_script_id)},
        )
    require_revision(if_match, script.revision, kind="script")
    parts = {"hook": " ".join(hook.split()), "body": " ".join(body.split()),
             "payoff": " ".join(payoff.split())}  # fmt: skip
    limits = {"hook": _MAX_HOOK, "body": _MAX_BODY, "payoff": _MAX_PAYOFF}
    problems = [f"{k} must be 1-{limits[k]} characters" for k, v in parts.items()
                if not 1 <= len(v) <= limits[k]]  # fmt: skip
    if problems:
        raise ValidationFailedError("The script is invalid.", details={"errors": problems})
    if (parts["hook"], parts["body"], parts["payoff"]) == (script.hook, script.body, script.payoff):
        raise ValidationFailedError("The edit does not change the script.")
    narration = full_narration(parts["hook"], parts["body"], parts["payoff"])
    hits = prohibited_matches(narration, _prohibited(session, run))
    if hits:
        raise ValidationFailedError(
            "The script mentions a topic this channel prohibits.", details={"prohibited": hits}
        )
    last = session.scalar(select(func.max(Script.revision)).where(Script.run_id == run.id)) or 0
    words = len(narration.split())
    new = Script(
        run_id=run.id, revision=last + 1, parent_revision=script.revision, hook=parts["hook"],
        body=parts["body"], payoff=parts["payoff"], claim_ids=list(script.claim_ids),
        est_seconds=round(words / words_for_seconds(1), 1), word_count=words,
        language=script.language, author=ContentAuthor.OWNER.value,
    )  # fmt: skip
    session.add(new)
    session.flush()
    run.current_script_id = new.id
    invalidated = _reenter(session, run, RunStatus.STORYBOARDING,
                           reason=f"script edited (revision {new.revision})")  # fmt: skip
    append_run_event(session, run.id, RunEventType.REVISION_CREATED,
                     {"kind": "script", "id": str(new.id), "revision": new.revision})  # fmt: skip
    record_audit(
        session,
        actor_id=owner_id,
        action="script.edited",
        target_type="workflow_run",
        target_id=run.id,
        summary=f"script r{new.revision}",
    )
    return EditResult(run, new.id, new.revision, RunStatus(run.status), invalidated)


# ------------------------------------------------------------------------- storyboard
def _scene_changes(change: SceneChange) -> dict[str, Any]:
    values = {
        "visual_prompt": change.visual_prompt, "asset_type": change.asset_type,
        "motion": change.motion, "transition": change.transition,
    }  # fmt: skip
    return {k: v for k, v in values.items() if k in change.fields and v is not None}


def _keeps_asset(scene: Scene, updates: Mapping[str, Any]) -> bool:
    """A scene keeps its visual unless what it depicts (or a clip's motion) changed."""
    new_type = str(updates.get("asset_type", scene.asset_type))
    if updates.get("visual_prompt", scene.visual_prompt) != scene.visual_prompt:
        return False
    if new_type != scene.asset_type:
        return False
    is_clip = new_type == SceneAssetType.GENERATED_VIDEO.value
    return not (is_clip and updates.get("motion", scene.motion) != scene.motion)


def _new_storyboard(
    session: Session, ctx: WorkflowContext, run: WorkflowRun, board: Storyboard, *,
    updates: Mapping[uuid.UUID, Mapping[str, Any]], regenerate: frozenset[uuid.UUID],
) -> Storyboard:  # fmt: skip
    scenes = list(
        session.scalars(
            select(Scene).where(Scene.storyboard_id == board.id).order_by(Scene.scene_index)
        )
    )
    unknown = (set(updates) | regenerate) - {s.id for s in scenes}
    if unknown:
        raise StaleRevisionError(
            "Some scenes are not in the current storyboard revision.",
            details={"scene_ids": sorted(str(u) for u in unknown)},
        )
    last = session.scalar(
        select(func.max(Storyboard.revision)).where(Storyboard.run_id == run.id)
    ) or 0  # fmt: skip
    new = Storyboard(
        run_id=run.id, revision=last + 1, script_id=board.script_id,
        total_duration_ms=board.total_duration_ms, style=dict(board.style),
        author=ContentAuthor.OWNER.value, schema_version=board.schema_version,
    )  # fmt: skip
    session.add(new)
    session.flush()
    ready = set(
        session.scalars(
            select(Asset.id).where(
                Asset.id.in_([s.asset_id for s in scenes if s.asset_id]),
                Asset.status == AssetStatus.READY.value,
            )
        )
    )
    for scene in scenes:
        change = dict(updates.get(scene.id, {}))
        if isinstance(change.get("asset_type"), SceneAssetType):
            change["asset_type"] = change["asset_type"].value
        reuse = (
            scene.id not in regenerate and _keeps_asset(scene, change) and (scene.asset_id in ready)
        )
        new_type = str(change.get("asset_type", scene.asset_type))
        session.add(
            Scene(
                storyboard_id=new.id, scene_index=scene.scene_index, start_ms=scene.start_ms,
                duration_ms=scene.duration_ms, narration=scene.narration,
                visual_prompt=change.get("visual_prompt", scene.visual_prompt),
                asset_type=new_type,
                asset_id=scene.asset_id if reuse else None,
                claim_ids=list(scene.claim_ids), motion=change.get("motion", scene.motion),
                transition=change.get("transition", scene.transition),
                # A scene that needs a new visual is re-quoted at today's prices.
                est_cost_micro_usd=(
                    scene.est_cost_micro_usd if reuse else scene_estimate(ctx, new_type)
                ),
                variant=scene.variant + (1 if scene.id in regenerate else 0),
            )
        )  # fmt: skip
    session.flush()
    return new


def _validate_storyboard(session: Session, run: WorkflowRun, board: Storyboard) -> None:
    rows = session.scalars(select(Scene).where(Scene.storyboard_id == board.id)).all()
    allowed = {t.value for t in SUPPORTED_ASSET_TYPES}
    bad = [s.scene_index for s in rows if s.asset_type not in allowed]
    if bad:
        raise ValidationFailedError(
            "Some scenes use an asset type that is not available yet (motion graphics arrive "
            "in M5).",
            details={"scenes": bad},
        )
    brief = session.get_one(Brief, run.brief_id)
    videos = sum(s.asset_type == SceneAssetType.GENERATED_VIDEO.value for s in rows)
    limit = max_generated_video_scenes(brief.target_seconds)
    if videos > limit:
        raise ValidationFailedError(
            f"At most {limit} generated-video scene(s) are allowed for this length.",
            details={"generated_video_scenes": videos},
        )
    hits = prohibited_matches(" ".join(s.visual_prompt for s in rows), _prohibited(session, run))
    if hits:
        raise ValidationFailedError(
            "A visual prompt mentions a topic this channel prohibits.",
            details={"prohibited": hits},
        )


def _reenter_generation(
    session: Session, ctx: WorkflowContext, run: WorkflowRun, board: Storyboard, *, reason: str
) -> int:
    run.current_storyboard_id = board.id
    session.flush()
    estimate = generation_estimate(ctx, session, run)
    threshold = _approval_policy(session, run).spend_auto_approve_micro_usd
    target = RunStatus.GENERATING if estimate <= threshold else RunStatus.AWAITING_SPEND_APPROVAL
    return _reenter(session, run, target, reason=reason, estimate=estimate)


def _current_board(
    session: Session, board_id: uuid.UUID, owner_id: uuid.UUID
) -> tuple[Storyboard, WorkflowRun]:
    board = session.get(Storyboard, board_id)
    if board is None:
        raise NotFoundError("Storyboard not found.", details={"storyboard_id": str(board_id)})
    run = _editable_run(session, board.run_id, owner_id, allow_recoverable=True)
    if run.current_storyboard_id != board.id:
        raise StaleRevisionError(
            "This is not the current storyboard revision.",
            details={"current_storyboard_id": str(run.current_storyboard_id)},
        )
    script_changed = board.script_id != run.current_script_id
    if script_changed:  # pragma: no cover - a script edit always re-plans first
        raise ConflictError("The script changed; wait for the new storyboard.")
    return board, run


def edit_storyboard(
    session: Session, ctx: WorkflowContext, storyboard_id: uuid.UUID, *, owner_id: uuid.UUID,
    if_match: int | None, changes: Sequence[SceneChange],
) -> EditResult:  # fmt: skip
    board, run = _current_board(session, storyboard_id, owner_id)
    require_revision(if_match, board.revision, kind="storyboard")
    updates = {c.scene_id: _scene_changes(c) for c in changes}
    updates = {k: v for k, v in updates.items() if v}
    if not updates:
        raise ValidationFailedError("The edit does not change any scene.")
    current = {
        s.id: s for s in session.scalars(select(Scene).where(Scene.storyboard_id == board.id))
    }

    def differs(scene_id: uuid.UUID, values: Mapping[str, Any]) -> bool:
        if scene_id not in current:
            return True  # rejected as stale by _new_storyboard
        scene = current[scene_id]
        return any(str(getattr(v, "value", v)) != str(getattr(scene, k)) for k, v in values.items())

    effective = {sid: values for sid, values in updates.items() if differs(sid, values)}
    if not effective:
        raise ValidationFailedError("The edit does not change any scene.")
    new = _new_storyboard(session, ctx, run, board, updates=effective, regenerate=frozenset())
    _validate_storyboard(session, run, new)
    invalidated = _reenter_generation(
        session, ctx, run, new, reason=f"storyboard edited (revision {new.revision})"
    )
    append_run_event(session, run.id, RunEventType.REVISION_CREATED,
                     {"kind": "storyboard", "id": str(new.id), "revision": new.revision,
                      "scenes_changed": len(effective)})  # fmt: skip
    record_audit(
        session,
        actor_id=owner_id,
        action="storyboard.edited",
        target_type="workflow_run",
        target_id=run.id,
        summary=f"storyboard r{new.revision}, {len(effective)} scene(s)",
    )
    return EditResult(run, new.id, new.revision, RunStatus(run.status), invalidated,
                      run.spend_estimate_micro_usd)  # fmt: skip


def regenerate_scene(
    session: Session, ctx: WorkflowContext, scene_id: uuid.UUID, *, owner_id: uuid.UUID,
    if_match: int | None = None,
) -> EditResult:  # fmt: skip
    """A new variant of one scene's visual; every other scene keeps its asset."""
    scene = session.get(Scene, scene_id)
    if scene is None:
        raise NotFoundError("Scene not found.", details={"scene_id": str(scene_id)})
    board, run = _current_board(session, scene.storyboard_id, owner_id)
    if if_match is not None:
        require_revision(if_match, board.revision, kind="storyboard")
    new = _new_storyboard(session, ctx, run, board, updates={}, regenerate=frozenset({scene.id}))
    invalidated = _reenter_generation(
        session, ctx, run, new, reason=f"scene {scene.scene_index} regenerated"
    )
    append_run_event(session, run.id, RunEventType.REVISION_CREATED, {
        "kind": "storyboard", "id": str(new.id), "revision": new.revision,
        "regenerated_scene_index": scene.scene_index,
    })  # fmt: skip
    record_audit(
        session,
        actor_id=owner_id,
        action="scene.regenerated",
        target_type="workflow_run",
        target_id=run.id,
        summary=f"scene {scene.scene_index}, storyboard r{new.revision}",
    )
    return EditResult(run, new.id, new.revision, RunStatus(run.status), invalidated,
                      run.spend_estimate_micro_usd)  # fmt: skip


# --------------------------------------------------------------------------- metadata
def edit_metadata(
    session: Session, settings: Settings, metadata_id: uuid.UUID, *, owner_id: uuid.UUID,
    if_match: int | None, changes: Mapping[str, Any],
) -> EditResult:  # fmt: skip
    """New metadata revision; the render stays, the approval does not."""
    row = session.get(PublishMetadata, metadata_id)
    if row is None:
        raise NotFoundError("Metadata not found.", details={"metadata_id": str(metadata_id)})
    run = _editable_run(session, row.run_id, owner_id, allow_recoverable=False)
    if run.current_metadata_id != row.id:
        raise StaleRevisionError(
            "This is not the current metadata revision.",
            details={"current_metadata_id": str(run.current_metadata_id)},
        )
    require_revision(if_match, row.revision, kind="metadata")
    current = production.metadata_content(row)
    try:
        content = PublishMetadataContent.model_validate({**current.model_dump(), **dict(changes)})
    except ValidationError as exc:
        raise ValidationFailedError(
            "The metadata is invalid.",
            details={"errors": [{"loc": [str(p) for p in e["loc"]], "msg": e["msg"]}
                                for e in exc.errors()]},
        ) from exc  # fmt: skip
    if content == current:
        raise ValidationFailedError("The edit does not change the metadata.")
    text = " ".join([content.title, content.description, *content.tags])
    hits = prohibited_matches(text, _prohibited(session, run))
    if hits:
        raise ValidationFailedError(
            "The metadata mentions a topic this channel prohibits.", details={"prohibited": hits}
        )
    if not content.contains_synthetic_media:
        raise ValidationFailedError(
            "This video contains AI-generated media, so it must stay marked as synthetic "
            "(containsSyntheticMedia)."
        )
    new = PublishMetadata(
        run_id=run.id, revision=production.next_metadata_revision(session, run.id),
        parent_revision=row.revision, script_id=row.script_id, title=content.title,
        description=content.description, tags=list(content.tags), language=content.language,
        contains_synthetic_media=content.contains_synthetic_media,
        author=ContentAuthor.OWNER.value, schema_version=content.schema_version,
        sha256=metadata_sha256(content, channel_id=run.channel_id),
    )  # fmt: skip
    session.add(new)
    session.flush()
    run.current_metadata_id = new.id
    invalidated = _reenter(session, run, RunStatus.AWAITING_PUBLISH_APPROVAL,
                           reason=f"metadata edited (revision {new.revision})")  # fmt: skip
    production.store_review(session, settings, run)
    append_run_event(session, run.id, RunEventType.REVISION_CREATED,
                     {"kind": "metadata", "id": str(new.id), "revision": new.revision})  # fmt: skip
    record_audit(
        session,
        actor_id=owner_id,
        action="metadata.edited",
        target_type="workflow_run",
        target_id=run.id,
        summary=f"metadata r{new.revision}",
    )
    return EditResult(run, new.id, new.revision, RunStatus(run.status), invalidated)
