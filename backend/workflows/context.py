"""Everything a workflow node needs, built once per process (or injected by tests)."""

from __future__ import annotations

import tempfile
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from backend.budget.guard import BudgetGuard, SpendScope
from backend.core.seeds import stable_int
from backend.core.settings import Settings
from backend.db.models import Brief, Channel, ChannelProfile, WorkflowRun
from backend.domain.brief import ApprovalPolicy
from backend.providers.registry import ProviderRegistry
from backend.providers.storage.base import ObjectStorage


@dataclass(frozen=True, slots=True)
class WorkflowContext:
    settings: Settings
    sessions: sessionmaker[Session]
    registry: ProviderRegistry
    storage: ObjectStorage
    guard: BudgetGuard

    @contextmanager
    def scratch(self) -> Iterator[Path]:
        """A private scratch directory for one job, removed afterwards."""
        root = self.settings.scratch_dir
        if root is not None:
            root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="youagent-", dir=root) as path:
            yield Path(path)


@dataclass(frozen=True, slots=True)
class RunFacts:
    """Immutable facts about a run, loaded at the start of each node."""

    run_id: uuid.UUID
    brief_id: uuid.UUID
    channel_id: uuid.UUID
    owner_id: uuid.UUID
    sequence: int
    prompt: str
    niche: str | None
    style: str | None
    language: str
    target_seconds: int
    approval_policy: ApprovalPolicy
    voice: str
    seed: int
    prohibited_topics: tuple[str, ...]

    @property
    def scope(self) -> SpendScope:
        return SpendScope(owner_id=self.owner_id, run_id=self.run_id)


def load_facts(session: Session, run_id: uuid.UUID) -> RunFacts:
    run = session.get_one(WorkflowRun, run_id)
    brief = session.get_one(Brief, run.brief_id)
    channel = session.get_one(Channel, run.channel_id)
    profile = session.scalar(
        select(ChannelProfile).where(ChannelProfile.channel_id == run.channel_id)
    )
    voice = (profile.voice.get("voice") if profile else None) or "default"
    return RunFacts(
        run_id=run.id,
        brief_id=brief.id,
        channel_id=channel.id,
        owner_id=channel.owner_id,
        sequence=run.sequence,
        prompt=brief.prompt,
        niche=brief.niche,
        style=brief.style,
        language=brief.language,
        target_seconds=brief.target_seconds,
        approval_policy=ApprovalPolicy.model_validate(brief.approval_policy or {}),
        voice=str(voice)[:64],
        seed=stable_int(brief.id, run.sequence) % (2**31),
        prohibited_topics=tuple(profile.prohibited_topics) if profile else (),
    )
