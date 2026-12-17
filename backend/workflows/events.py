"""Run events: the append-only progress stream behind SSE (D-030).

`run_events.seq` is an identity value assigned at INSERT, not at commit. Two concurrent
writers could therefore commit out of `seq` order, and a client resuming from
`seq > last_seen` would skip the event that committed late. Every insert takes the
transaction-scoped advisory lock `youagent.run_events` first, which serializes writers so
commit order equals `seq` order.

The lock is held until the writer's transaction ends, so run events must be written in
short transactions (a state change plus its event), never inside long-running work.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from enum import StrEnum
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.db.locks import advisory_xact_lock
from backend.db.models import RunEvent

RUN_EVENTS_LOCK = "youagent.run_events"
_MAX_STRING = 500


class RunEventType(StrEnum):
    CREATED = "run.created"
    STATUS_CHANGED = "run.status_changed"
    STEP_STARTED = "step.started"
    STEP_SUCCEEDED = "step.succeeded"
    STEP_FAILED = "step.failed"
    STEP_SKIPPED = "step.skipped"
    SPEND_APPROVAL_REQUIRED = "run.spend_approval_required"
    SPEND_DECIDED = "run.spend_decided"
    ASSET_READY = "asset.ready"
    RENDER_READY = "render.ready"
    QA_COMPLETED = "qa.completed"
    APPROVED = "run.approved"
    APPROVAL_INVALIDATED = "approval.invalidated"
    REVISION_CREATED = "revision.created"
    RETRIED = "run.retried"


def _clip(value: Any) -> Any:
    """Keep event payloads small; they are progress signals, never content copies."""
    if isinstance(value, str):
        return value[:_MAX_STRING]
    if isinstance(value, Mapping):
        return {str(k): _clip(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_clip(v) for v in value[:50]]
    return value


def append_run_event(
    session: Session, run_id: uuid.UUID, event_type: RunEventType, data: Mapping[str, Any]
) -> RunEvent:
    """Insert an event in the caller's transaction, under the ordering lock."""
    advisory_xact_lock(session, RUN_EVENTS_LOCK)
    event = RunEvent(run_id=run_id, type=event_type.value, data=_clip(dict(data)))
    session.add(event)
    session.flush()
    return event


def list_run_events(
    session: Session, run_id: uuid.UUID, *, after_seq: int = 0, limit: int = 100
) -> Sequence[RunEvent]:
    """Events of one run with `seq > after_seq`, oldest first (SSE resume cursor)."""
    return session.scalars(
        select(RunEvent)
        .where(RunEvent.run_id == run_id, RunEvent.seq > after_seq)
        .order_by(RunEvent.seq)
        .limit(limit)
    ).all()
