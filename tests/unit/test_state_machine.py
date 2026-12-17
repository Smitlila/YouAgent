"""M2a acceptance: every allowed transition succeeds, every other one is rejected.

The expected table below is written out independently of `TRANSITIONS`, so a change to the
state machine must be made (and reviewed) in both places.
"""

from __future__ import annotations

import itertools

import pytest

from backend.core.errors import InvalidTransitionError
from backend.domain.enums import RunStatus as S
from backend.workflows.state_machine import (
    PROCESSING,
    TERMINAL,
    TRANSITIONS,
    can_transition,
    require_transition,
)

STOP = {"failed", "blocked", "canceled"}
RESUME = {"researching", "scripting", "storyboarding", "generating", "rendering",
          "quality_review"}  # fmt: skip
EXPECTED: dict[str, set[str]] = {
    "queued": {"researching"} | STOP,
    "researching": {"scripting"} | STOP,
    "scripting": {"storyboarding"} | STOP,
    "storyboarding": {"awaiting_spend_approval", "generating"} | STOP,
    "awaiting_spend_approval": {"generating", "canceled"},
    "generating": {"rendering"} | STOP,
    "rendering": {"quality_review"} | STOP,
    "quality_review": {"awaiting_publish_approval"} | STOP,
    "awaiting_publish_approval": {"approved", "canceled", "storyboarding", "generating",
                                  "awaiting_spend_approval"},
    "approved": {"scheduled", "canceled", "storyboarding", "generating",
                 "awaiting_spend_approval", "awaiting_publish_approval"},
    "scheduled": {"uploading", "canceled", "storyboarding", "generating",
                  "awaiting_spend_approval", "awaiting_publish_approval"},
    "uploading": {"published", "upload_unknown"},
    "upload_unknown": {"published", "blocked"},
    "failed": RESUME | {"awaiting_spend_approval", "canceled"},
    "blocked": RESUME | {"awaiting_spend_approval", "canceled"},
    "published": set(),
    "canceled": set(),
}  # fmt: skip

ALL_PAIRS = list(itertools.product(list(S), repeat=2))


def test_expected_table_covers_every_status() -> None:
    assert set(EXPECTED) == {s.value for s in S}
    assert set(TRANSITIONS) == set(S)


@pytest.mark.parametrize(("current", "target"), ALL_PAIRS, ids=lambda s: s.value)
def test_transition_matrix(current: S, target: S) -> None:
    allowed = target.value in EXPECTED[current.value]
    assert can_transition(current, target) is allowed
    if allowed:
        require_transition(current, target)
    else:
        with pytest.raises(InvalidTransitionError) as raised:
            require_transition(current, target)
        assert raised.value.details == {"from": current.value, "to": target.value}


def test_terminal_states_have_no_exits_and_cancel_is_never_allowed_mid_upload() -> None:
    assert {S.PUBLISHED, S.CANCELED} == TERMINAL
    assert not can_transition(S.UPLOADING, S.CANCELED)
    assert not can_transition(S.UPLOAD_UNKNOWN, S.CANCELED)
    assert all(can_transition(s, S.CANCELED) for s in PROCESSING)


def test_matrix_size_is_pinned() -> None:
    assert sum(len(targets) for targets in TRANSITIONS.values()) == sum(
        len(targets) for targets in EXPECTED.values()
    )
