"""Shared behaviour of the mock adapters: deterministic job IDs, optional latency, no cancel."""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass
from functools import lru_cache
from importlib import resources
from typing import Any, ClassVar

from backend.core.seeds import stable_int
from backend.domain.enums import ProviderTier
from backend.editing.proc import MediaTools
from backend.providers.base import (
    Capabilities,
    JobState,
    ProviderCategory,
    ProviderError,
    ProviderErrorKind,
    ProviderJob,
)
from backend.providers.config import ProviderEntry

MOCK_LABEL = "MOCK"
__all__ = ["MOCK_LABEL", "AdapterContext", "MockAdapter", "demo_corpus", "stable_int"]


@dataclass(frozen=True, slots=True)
class AdapterContext:
    """Process-level facilities an adapter may need (never secrets for mock adapters)."""

    media_tools: MediaTools


class MockAdapter:
    """Base class: synchronous unless `asynchronous` is set; cancel is not supported."""

    category: ClassVar[ProviderCategory]
    asynchronous: ClassVar[bool] = False

    def __init__(self, name: str, entry: ProviderEntry, context: AdapterContext) -> None:
        if entry.tier != ProviderTier.MOCK:
            raise ValueError("mock adapters only serve mock-tier entries")
        self._name = name
        self._entry = entry
        self._context = context
        self._latency_s = max(0, int(entry.options.get("latency_ms", 0))) / 1000

    @property
    def name(self) -> str:
        return self._name

    @property
    def model(self) -> str:
        return self._entry.model

    def features(self) -> dict[str, Any]:
        return {}

    def capabilities(self) -> Capabilities:
        return Capabilities(
            category=self.category,
            provider=self._name,
            model=self._entry.model,
            tier=ProviderTier.MOCK,
            asynchronous=self.asynchronous,
            supports_cancel=False,
            features=self.features(),
        )

    def submit_job(self, idempotency_key: str) -> ProviderJob:
        digest = hashlib.sha256(f"{self._name}:{idempotency_key}".encode()).hexdigest()[:32]
        return ProviderJob(
            provider=self._name,
            model=self._entry.model,
            external_job_id=f"mock-{digest}",
            state=JobState.RUNNING if self.asynchronous else JobState.SUCCEEDED,
        )

    def status(self, job: ProviderJob) -> ProviderJob:
        if job.provider != self._name:
            raise ProviderError(
                ProviderErrorKind.PERMANENT, "job belongs to another provider", provider=self._name
            )
        return job.model_copy(update={"state": JobState.SUCCEEDED})

    def cancel(self, job: ProviderJob) -> ProviderJob:
        raise ProviderError(
            ProviderErrorKind.PERMANENT, "mock jobs cannot be canceled", provider=self._name
        )

    def simulate_latency(self) -> None:
        if self._latency_s:
            time.sleep(self._latency_s)


@dataclass(frozen=True, slots=True)
class CorpusDocument:
    topic_key: str
    topic_title: str
    url: str
    title: str
    content: str


@dataclass(frozen=True, slots=True)
class DemoCorpus:
    publisher: str
    license_note: str
    documents: tuple[CorpusDocument, ...]

    def topic_of(self, url: str) -> tuple[str, str] | None:
        for doc in self.documents:
            if doc.url == url:
                return doc.topic_key, doc.topic_title
        return None


@lru_cache(maxsize=1)
def demo_corpus() -> DemoCorpus:
    raw = resources.files("backend.providers.mock").joinpath("data/demo_corpus.json").read_text()
    data = json.loads(raw)
    docs = tuple(
        CorpusDocument(
            topic_key=topic["key"],
            topic_title=topic["title"],
            url=f"https://demo-corpus.youagent.invalid/tessaly/{doc['slug']}",
            title=doc["title"],
            content=doc["content"],
        )
        for topic in data["topics"]
        for doc in topic["documents"]
    )
    return DemoCorpus(
        publisher=data["publisher"], license_note=data["license_note"], documents=docs
    )
