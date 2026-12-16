"""Mock search over the fictional demo corpus. Results are labelled as fixture data."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from backend.budget.pricing import PriceUnit
from backend.core.clock import utcnow
from backend.providers.base import (
    ProviderCategory,
    ProviderJob,
    SearchHit,
    SearchRequest,
    SearchResult,
    UsageReport,
)
from backend.providers.mock.common import MockAdapter, demo_corpus

_WORD = re.compile(r"[a-z0-9]+")


def _terms(text: str) -> set[str]:
    return {w for w in _WORD.findall(text.lower()) if len(w) > 2}


class MockSearch(MockAdapter):
    category = ProviderCategory.SEARCH

    def features(self) -> dict[str, Any]:
        return {"corpus": "fictional demo corpus (Tessaly)"}

    def estimate_usage(self, request: SearchRequest) -> UsageReport:
        return UsageReport(quantities={PriceUnit.REQUEST: 1})

    def submit(self, request: SearchRequest, *, idempotency_key: str) -> ProviderJob:
        return self.submit_job(idempotency_key)

    def fetch_result(
        self, request: SearchRequest, job: ProviderJob, *, workdir: Path
    ) -> SearchResult:
        self.simulate_latency()
        corpus = demo_corpus()
        query = _terms(request.query)
        scored = []
        for index, doc in enumerate(corpus.documents):
            title_terms = _terms(doc.topic_title) | _terms(doc.title)
            score = 3 * len(query & title_terms) + len(query & _terms(doc.content))
            scored.append((-score, index, doc))
        scored.sort()
        retrieved_at = utcnow()
        hits = tuple(
            SearchHit(
                url=doc.url,
                title=doc.title,
                publisher=corpus.publisher,
                snippet=doc.content.split(". ")[0] + ".",
                content=doc.content,
                retrieved_at=retrieved_at,
                license_note=corpus.license_note,
            )
            for _, _, doc in scored[: request.max_results]
        )
        return SearchResult(hits=hits, usage=self.estimate_usage(request))
