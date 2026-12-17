"""Approvals bound to exact bytes, and the publish request that checks them (D-015, D-044).

An approval records the SHA-256 of the final render, the SHA-256 of the exact metadata
revision (canonical form, channel included), the channel and the schedule. The owner sends
both hashes with the request, so they approve exactly what they reviewed: if either no
longer matches the run's current render or metadata, the request is `stale_revision`.

Any later edit invalidates the active approval (`invalidate_run_approvals`). A publish
request re-verifies the binding at request time (`verify_approval`), so changing a single
byte of the metadata means the old approval no longer works: re-approval is required.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from backend.core.clock import utcnow
from backend.core.errors import (
    ApprovalRequiredError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
    ProviderDisabledError,
    StaleRevisionError,
    ValidationFailedError,
)
from backend.db.audit import record_audit
from backend.db.models import (
    Approval,
    Channel,
    PublishMetadata,
    Render,
    WorkflowRun,
)
from backend.domain.enums import (
    ApprovalStatus,
    ConnectionStatus,
    PrivacyStatus,
    RenderKind,
    RenderStatus,
    RunStatus,
)
from backend.workflows.events import RunEventType, append_run_event
from backend.workflows.runs import get_run, transition_run

APPROVABLE = frozenset({RunStatus.AWAITING_PUBLISH_APPROVAL})
PUBLISHABLE = frozenset({RunStatus.APPROVED, RunStatus.SCHEDULED})


@dataclass(frozen=True, slots=True)
class ApprovalRequest:
    render_sha256: str
    metadata_sha256: str
    scheduled_at: datetime | None = None
    privacy_status: PrivacyStatus = PrivacyStatus.PRIVATE


def owned_channel(session: Session, channel_id: uuid.UUID, owner_id: uuid.UUID) -> Channel:
    channel = session.get_one(Channel, channel_id)
    if channel.owner_id != owner_id:
        raise ForbiddenError("This channel belongs to another account.")
    return channel


def approve_render(
    session: Session, render_id: uuid.UUID, *, owner_id: uuid.UUID, request: ApprovalRequest
) -> Approval:
    """Approve the run's current final render with its current metadata (caller commits)."""
    render = session.get(Render, render_id)
    if render is None:
        raise NotFoundError("Render not found.", details={"render_id": str(render_id)})
    run = get_run(session, render.run_id, for_update=True)
    channel = owned_channel(session, run.channel_id, owner_id)
    existing = session.scalar(
        select(Approval).where(
            Approval.render_id == render.id, Approval.status == ApprovalStatus.ACTIVE.value
        )
    )
    if existing is not None and (
        existing.render_sha256,
        existing.metadata_sha256,
        existing.privacy_status,
        existing.scheduled_at,
    ) == (
        request.render_sha256,
        request.metadata_sha256,
        request.privacy_status.value,
        request.scheduled_at,
    ):
        return existing  # the same approval again: idempotent
    if RunStatus(run.status) not in APPROVABLE:
        raise ConflictError(
            "This run is not waiting for publish approval.", details={"status": run.status}
        )
    if render.kind != RenderKind.FINAL.value or render.status != RenderStatus.READY.value:
        raise ConflictError("Only a ready final render can be approved.")
    if render.id != run.current_render_id or render.sha256 != request.render_sha256:
        raise StaleRevisionError(
            "The render changed since it was reviewed. Review the current render and approve "
            "again.",
            details={"current_render_id": str(run.current_render_id)},
        )
    metadata = (
        session.get(PublishMetadata, run.current_metadata_id) if run.current_metadata_id else None
    )
    if metadata is None or metadata.sha256 != request.metadata_sha256:
        raise StaleRevisionError(
            "The metadata changed since it was reviewed. Review the current metadata and "
            "approve again.",
            details={"current_metadata_id": str(run.current_metadata_id)},
        )
    if request.privacy_status != PrivacyStatus.PRIVATE and not channel.public_publishing_enabled:
        raise ValidationFailedError(
            "Only private uploads can be approved until public publishing is enabled for "
            "this channel (spec §04).",
            details={"privacy_status": request.privacy_status.value},
        )
    if request.scheduled_at is not None and request.scheduled_at <= utcnow():
        raise ValidationFailedError("The schedule must be in the future.")
    approval = Approval(
        render_id=render.id, channel_id=channel.id, render_sha256=render.sha256,
        metadata_sha256=metadata.sha256, publish_metadata_id=metadata.id,
        publish_metadata={"title": metadata.title, "revision": metadata.revision},
        privacy_status=request.privacy_status.value, scheduled_at=request.scheduled_at,
        approver_id=owner_id, approved_at=utcnow(), status=ApprovalStatus.ACTIVE.value,
    )  # fmt: skip
    session.add(approval)
    session.flush()
    transition_run(
        session, run.id, RunStatus.APPROVED, expected=RunStatus.AWAITING_PUBLISH_APPROVAL
    )
    append_run_event(session, run.id, RunEventType.APPROVED, {
        "approval_id": str(approval.id), "render_id": str(render.id),
        "render_sha256": render.sha256, "metadata_sha256": metadata.sha256,
    })  # fmt: skip
    record_audit(
        session,
        actor_id=owner_id,
        action="render.approved",
        target_type="workflow_run",
        target_id=run.id,
        summary=f"render {render.id} metadata r{metadata.revision}",
    )
    return approval


def invalidate_run_approvals(session: Session, run_id: uuid.UUID, *, reason: str) -> int:
    """Invalidate every active approval of a run's renders (an edit happened)."""
    invalidated = session.execute(
        update(Approval)
        .where(
            Approval.status == ApprovalStatus.ACTIVE.value,
            Approval.render_id.in_(select(Render.id).where(Render.run_id == run_id)),
        )
        .values(
            status=ApprovalStatus.INVALIDATED.value,
            invalidated_at=utcnow(),
            invalidated_reason=reason[:500],
            updated_at=utcnow(),
        )
        .returning(Approval.id)
    ).all()
    for (approval_id,) in invalidated:
        append_run_event(session, run_id, RunEventType.APPROVAL_INVALIDATED,
                         {"approval_id": str(approval_id), "reason": reason})  # fmt: skip
    return len(invalidated)


def verify_approval(session: Session, approval_id: uuid.UUID, *, owner_id: uuid.UUID) -> Approval:
    """The approval, if it is active and still bound to the run's current bytes."""
    approval = session.get(Approval, approval_id)
    if approval is None:
        raise NotFoundError("Approval not found.", details={"approval_id": str(approval_id)})
    owned_channel(session, approval.channel_id, owner_id)
    render = session.get_one(Render, approval.render_id)
    run: WorkflowRun = get_run(session, render.run_id)
    metadata = (
        session.get(PublishMetadata, run.current_metadata_id) if run.current_metadata_id else None
    )
    problems: list[str] = []
    if approval.status != ApprovalStatus.ACTIVE.value:
        problems.append(f"the approval was invalidated ({approval.invalidated_reason})")
    if RunStatus(run.status) not in PUBLISHABLE:
        problems.append(f"the run is {run.status}")
    if render.id != run.current_render_id or render.sha256 != approval.render_sha256:
        problems.append("the render changed after approval")
    if metadata is None or metadata.sha256 != approval.metadata_sha256:
        problems.append("the metadata changed after approval")
    if run.channel_id != approval.channel_id:
        problems.append("the channel changed after approval")
    if problems:
        raise ApprovalRequiredError(
            "Re-approval is required: " + "; ".join(problems) + ".",
            details={"approval_id": str(approval_id), "problems": problems},
        )
    return approval


def request_publish(session: Session, approval_id: uuid.UUID, *, owner_id: uuid.UUID) -> None:
    """Check the approval binding, then the channel connection (YouTube arrives in M6).

    Nothing is created here before the channel is connected: refusing is honest, while a
    "pending" job with no publisher would be a fake success.
    """
    approval = verify_approval(session, approval_id, owner_id=owner_id)
    channel = session.get_one(Channel, approval.channel_id)
    if channel.connection_status != ConnectionStatus.CONNECTED.value:
        raise ProviderDisabledError(
            "This channel is not connected to YouTube. Connecting channels and publishing "
            "arrive in phase M6; the approval stays valid until something changes.",
            details={"approval_id": str(approval.id), "channel_id": str(channel.id)},
        )
    raise ProviderDisabledError(  # pragma: no cover - no channel can be connected before M6
        "The YouTube publisher is not available yet (phase M6)."
    )
