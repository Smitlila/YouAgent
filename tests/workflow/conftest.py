"""Workflow tests: the creative pipeline end to end with mock providers.

They need the same real infrastructure as the integration tests (PostgreSQL, Redis,
Garage), so the integration fixtures (including the autouse clean-up) are reused here.
Runs are executed in-process with `run_inline`, which plays the role of the two Celery
queues; `test_worker_crash.py` uses real Celery worker processes instead.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import yaml
from langgraph.checkpoint.postgres import PostgresSaver
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from backend.agents.orchestrator import create_brief
from backend.budget.guard import BudgetGuard
from backend.core.settings import Settings
from backend.db.models import Channel, ChannelProfile
from backend.domain.brief import ApprovalPolicy, ProductionBrief
from backend.editing.proc import MediaTools
from backend.providers.config import ProvidersConfig
from backend.providers.mock.common import AdapterContext
from backend.providers.registry import ProviderRegistry
from backend.providers.storage.s3 import S3Storage
from backend.workflows.checkpointer import create_checkpointer_pool
from backend.workflows.context import WorkflowContext
from backend.workflows.executor import AdvanceResult, Outcome, advance
from backend.workflows.graph import Queue
from tests.integration import conftest as integration
from tests.integration.conftest import ROOT, Owner

# The integration fixtures (and the autouse clean-up), re-exported for this directory:
# pytest collects fixtures from a conftest module's attributes.
_clean_state = integration._clean_state
db = integration.db
engine = integration.engine
make_client = integration.make_client
owner = integration.owner
redis_client = integration.redis_client
session_factory = integration.session_factory
settings = integration.settings
storage = integration.storage

DEFAULT_CONFIG = ROOT / "config" / "providers.yaml"


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        if Path(str(item.fspath)).is_relative_to(Path(__file__).parent):
            item.add_marker(pytest.mark.integration)


def load_config(**overrides: Any) -> dict[str, Any]:
    """The default providers.yaml as a dict, with per-provider overrides merged in."""
    data: dict[str, Any] = yaml.safe_load(DEFAULT_CONFIG.read_text())
    for name, patch in overrides.items():
        data["providers"][name.replace("_", "-")].update(patch)
    return data


def priced(rate: int, unit: str) -> dict[str, Any]:
    """A test-only price for a mock provider, to exercise budget logic. Never in config/."""
    return {"pricing": {"components": [{"unit": unit, "rate_micro_usd": rate}]}}


@pytest.fixture(scope="session")
def checkpointer(engine: Engine, settings: Settings) -> Iterator[PostgresSaver]:
    pool = create_checkpointer_pool(settings)
    yield PostgresSaver(pool)
    pool.close()


ContextFactory = Callable[..., WorkflowContext]


@pytest.fixture
def make_context(
    settings: Settings, session_factory: sessionmaker[Session], storage: S3Storage
) -> ContextFactory:
    def factory(config: dict[str, Any] | None = None, **setting_overrides: Any) -> WorkflowContext:
        app_settings = (
            settings.model_copy(update=setting_overrides) if setting_overrides else settings
        )
        registry = ProviderRegistry(
            ProvidersConfig.model_validate(config or load_config()),
            live_mode=False,
            context=AdapterContext(media_tools=MediaTools.from_settings(app_settings)),
        )
        return WorkflowContext(
            settings=app_settings,
            sessions=session_factory,
            registry=registry,
            storage=storage,
            guard=BudgetGuard(session_factory, retry_margin_pct=registry.retry_margin_pct),
        )

    return factory


@pytest.fixture
def ctx(make_context: ContextFactory) -> WorkflowContext:
    return make_context()


@dataclass
class Runner:
    engine: Engine
    checkpointer: PostgresSaver

    def advance(
        self,
        ctx: WorkflowContext,
        run_id: uuid.UUID,
        queue: Queue = Queue.DEFAULT,
        decision: str | None = None,
    ) -> AdvanceResult:
        return advance(ctx, self.engine, self.checkpointer, run_id, queue=queue, decision=decision)

    def run_inline(
        self, ctx: WorkflowContext, run_id: uuid.UUID, decision: str | None = None
    ) -> list[AdvanceResult]:
        """Play both queues in-process until the run stops moving."""
        results = [self.advance(ctx, run_id, Queue.DEFAULT, decision)]
        while results[-1].outcome == Outcome.HANDOVER:
            assert len(results) < 10, results
            next_queue = results[-1].next_queue
            assert next_queue is not None
            results.append(self.advance(ctx, run_id, next_queue))
        return results


@pytest.fixture
def runner(engine: Engine, checkpointer: PostgresSaver) -> Runner:
    return Runner(engine, checkpointer)


@dataclass
class Channels:
    db: Session
    owner: Owner
    storage: S3Storage
    created: list[uuid.UUID]

    def create(
        self,
        *,
        monthly_micro_usd: int = 150_000_000,
        per_run_micro_usd: int = 5_000_000,
        prohibited: list[str] | None = None,
    ) -> Channel:
        channel = Channel(owner_id=self.owner.id, name=f"Test {len(self.created) + 1}")
        self.db.add(channel)
        self.db.flush()
        self.db.add(
            ChannelProfile(
                channel_id=channel.id,
                monthly_budget_micro_usd=monthly_micro_usd,
                per_run_budget_micro_usd=per_run_micro_usd,
                prohibited_topics=prohibited or [],
            )
        )
        self.db.commit()
        self.created.append(channel.id)
        return channel

    def brief(
        self,
        channel: Channel,
        *,
        count: int = 1,
        prompt: str = "Two science Shorts",
        budget_limit_micro_usd: int | None = None,
        auto_approve_micro_usd: int = 0,
    ) -> list[uuid.UUID]:
        created = create_brief(
            self.db,
            owner_id=self.owner.id,
            brief=ProductionBrief(
                channel_id=channel.id,
                prompt=prompt,
                niche="science",
                count=count,
                style="cinematic",
                budget_limit_micro_usd=budget_limit_micro_usd,
                approval_policy=ApprovalPolicy(spend_auto_approve_micro_usd=auto_approve_micro_usd),
            ),
        )
        self.db.commit()
        return [run.id for run in created.runs]


@pytest.fixture
def channels(db: Session, owner: Owner, storage: S3Storage) -> Iterator[Channels]:
    helper = Channels(db=db, owner=owner, storage=storage, created=[])
    yield helper
    client = storage._client
    for channel_id in helper.created:
        prefix = f"channels/{channel_id}/"
        while True:
            listed = client.list_objects_v2(Bucket=storage.bucket, Prefix=prefix)
            contents = listed.get("Contents", [])
            for obj in contents:
                client.delete_object(Bucket=storage.bucket, Key=obj["Key"])
            if not listed.get("IsTruncated"):
                break
