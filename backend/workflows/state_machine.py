"""Authoritative workflow-run state machine (spec §05, ARCHITECTURE §5, D-007).

This table is the single source of truth for which status changes are legal. Every
status write goes through `require_transition` and a guarded `UPDATE … WHERE status =
:expected` (see `backend.workflows.runs.transition_run`), so two writers can never both
move a run out of the same state.

Rules beyond the happy path:
- **Cancel:** any non-terminal state except `uploading` and `upload_unknown` → `canceled`.
- **Fail / block:** any active processing state → `failed` (an error occurred) or `blocked`
  (the owner must act: budget, pricing, disabled provider, ambiguous paid outcome, or a
  stage that does not exist yet).
- **Retry:** `failed` / `blocked` → back to a processing stage (resume from checkpoint).
- **Edits after render:** `awaiting_publish_approval`, `approved` and `scheduled` can go back
  to `storyboarding` (script edit), `generating` (scene edit) or `awaiting_publish_approval`
  (metadata edit), which invalidates the approval. Never once `uploading` has started.
- **Edits that need new spend** (M2b, D-045): a scene edit or regeneration whose outstanding
  cost is above the auto-approve threshold goes to `awaiting_spend_approval` instead of
  `generating`, from the post-render states and from `failed` / `blocked`.
- Upload-side reconciliation outcomes from `blocked` are defined with the publisher in M6;
  they will be added to this table (and its table-driven test), never elsewhere.
"""

from __future__ import annotations

from collections.abc import Mapping

from backend.core.errors import InvalidTransitionError
from backend.domain.enums import RunStatus as S

# Stages a retry can resume into: the processing stages of the creative pipeline.
RESUMABLE_STAGES: frozenset[S] = frozenset(
    {S.RESEARCHING, S.SCRIPTING, S.STORYBOARDING, S.GENERATING, S.RENDERING, S.QUALITY_REVIEW}
)
# States in which a worker is (or should be) actively processing the run.
PROCESSING: frozenset[S] = frozenset({S.QUEUED, *RESUMABLE_STAGES})
_STOP = frozenset({S.FAILED, S.BLOCKED, S.CANCELED})
_EDIT_BACK = frozenset(
    {S.STORYBOARDING, S.AWAITING_SPEND_APPROVAL, S.GENERATING, S.AWAITING_PUBLISH_APPROVAL}
)

TRANSITIONS: Mapping[S, frozenset[S]] = {
    S.QUEUED: frozenset({S.RESEARCHING}) | _STOP,
    S.RESEARCHING: frozenset({S.SCRIPTING}) | _STOP,
    S.SCRIPTING: frozenset({S.STORYBOARDING}) | _STOP,
    S.STORYBOARDING: frozenset({S.AWAITING_SPEND_APPROVAL, S.GENERATING}) | _STOP,
    S.AWAITING_SPEND_APPROVAL: frozenset({S.GENERATING, S.CANCELED}),
    S.GENERATING: frozenset({S.RENDERING}) | _STOP,
    S.RENDERING: frozenset({S.QUALITY_REVIEW}) | _STOP,
    S.QUALITY_REVIEW: frozenset({S.AWAITING_PUBLISH_APPROVAL}) | _STOP,
    S.AWAITING_PUBLISH_APPROVAL: frozenset({S.APPROVED, S.CANCELED, *_EDIT_BACK})
    - {S.AWAITING_PUBLISH_APPROVAL},
    S.APPROVED: frozenset({S.SCHEDULED, S.CANCELED, *_EDIT_BACK}),
    S.SCHEDULED: frozenset({S.UPLOADING, S.CANCELED, *_EDIT_BACK}),
    S.UPLOADING: frozenset({S.PUBLISHED, S.UPLOAD_UNKNOWN}),
    S.UPLOAD_UNKNOWN: frozenset({S.PUBLISHED, S.BLOCKED}),
    S.FAILED: RESUMABLE_STAGES | {S.AWAITING_SPEND_APPROVAL, S.CANCELED},
    S.BLOCKED: RESUMABLE_STAGES | {S.AWAITING_SPEND_APPROVAL, S.CANCELED},
    S.PUBLISHED: frozenset(),
    S.CANCELED: frozenset(),
}

TERMINAL: frozenset[S] = frozenset(s for s, targets in TRANSITIONS.items() if not targets)


def can_transition(current: S, target: S) -> bool:
    return target in TRANSITIONS[current]


def require_transition(current: S, target: S) -> None:
    if not can_transition(current, target):
        raise InvalidTransitionError(
            f"A run cannot move from {current.value!r} to {target.value!r}.",
            details={"from": current.value, "to": target.value},
        )
