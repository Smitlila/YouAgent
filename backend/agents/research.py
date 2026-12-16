"""Research agent: collect sources for a topic and extract evidence-backed claims.

Every claim must quote its source. The quote is checked deterministically against the
source text; claims whose quote is not found are kept as `unsupported` and never reach the
script (spec §04: reject unsupported factual claims). Source text is untrusted data.
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime

from pydantic import BaseModel, ConfigDict

from backend.agents.base import UNTRUSTED_DATA_RULE, AgentTools, data_block
from backend.agents.schemas import ClaimProposals
from backend.agents.structured import generate_structured, schema_of
from backend.core.errors import ValidationFailedError
from backend.providers.base import LLMRequest, SearchRequest

SYSTEM = (
    "You are the research agent of a YouTube Shorts studio. Extract short factual claims "
    "about the topic. Each claim must cite one source by ref and quote, word for word, the "
    "sentence of that source that supports it. Express uncertainty through the confidence "
    "value. " + UNTRUSTED_DATA_RULE
)
MIN_SUPPORTED_CLAIMS = 2
# A quote counts as evidence only if it is at least this many words, found verbatim (after
# whitespace and case folding) in its source: blank or fragment quotes support nothing.
MIN_QUOTE_WORDS = 4
_MAX_SOURCES = 4
_SPACES = re.compile(r"\s+")


class InsufficientEvidenceError(ValidationFailedError):
    pass


class SourceDraft(BaseModel):
    model_config = ConfigDict(frozen=True)

    ref: str
    url: str
    title: str
    publisher: str | None
    retrieved_at: datetime
    content_sha256: str
    license_note: str | None
    content: str


class ClaimDraft(BaseModel):
    model_config = ConfigDict(frozen=True)

    ref: str
    text: str
    source_ref: str
    evidence_quote: str
    confidence: float
    supported: bool


class ResearchOutput(BaseModel):
    model_config = ConfigDict(frozen=True)

    sources: tuple[SourceDraft, ...]
    claims: tuple[ClaimDraft, ...]

    @property
    def supported_claims(self) -> tuple[ClaimDraft, ...]:
        return tuple(c for c in self.claims if c.supported)


def _squash(text: str) -> str:
    return _SPACES.sub(" ", text).strip().lower()


def _quote_supports(quote: str, content: str) -> bool:
    squashed = _squash(quote)
    return len(squashed.split()) >= MIN_QUOTE_WORDS and squashed in _squash(content)


def research_topic(tools: AgentTools, *, topic: str, language: str, seed: int) -> ResearchOutput:
    hits = tools.search(SearchRequest(query=topic, max_results=_MAX_SOURCES, language=language))
    sources: list[SourceDraft] = []
    seen_urls: set[str] = set()
    for hit in hits.hits:
        if hit.url in seen_urls or not hit.content.strip():
            continue
        seen_urls.add(hit.url)
        sources.append(
            SourceDraft(
                ref=f"s{len(sources) + 1}",
                url=hit.url,
                title=hit.title,
                publisher=hit.publisher,
                retrieved_at=hit.retrieved_at,
                content_sha256=hashlib.sha256(hit.content.encode()).hexdigest(),
                license_note=hit.license_note,
                content=hit.content,
            )
        )
    if not sources:
        raise InsufficientEvidenceError(f"No usable sources were found for {topic!r}.")
    by_ref = {s.ref: s for s in sources}
    request = LLMRequest(
        task="research.extract_claims",
        system=SYSTEM,
        prompt=(
            f"Topic: {topic}\nExtract up to 12 claims.\n"
            + data_block(
                "sources",
                [{"ref": s.ref, "title": s.title, "content": s.content} for s in sources],
            )
        ),
        output_schema=schema_of(ClaimProposals),
        max_output_tokens=3000,
        context={
            "topic": topic,
            "seed": seed,
            "sources": [{"ref": s.ref, "title": s.title, "content": s.content} for s in sources],
        },
    )

    def check(value: ClaimProposals) -> list[str]:
        return [
            f"claim {i + 1} cites unknown source ref {c.source_ref!r}"
            for i, c in enumerate(value.claims)
            if c.source_ref not in by_ref
        ]

    proposals = generate_structured(tools.llm, request, ClaimProposals, check=check)
    claims = tuple(
        ClaimDraft(
            ref=f"c{i + 1}",
            text=c.text,
            source_ref=c.source_ref,
            evidence_quote=c.evidence_quote,
            confidence=c.confidence,
            supported=_quote_supports(c.evidence_quote, by_ref[c.source_ref].content),
        )
        for i, c in enumerate(proposals.claims)
    )
    output = ResearchOutput(sources=tuple(sources), claims=claims)
    if len(output.supported_claims) < MIN_SUPPORTED_CLAIMS:
        raise InsufficientEvidenceError(
            f"Only {len(output.supported_claims)} claim(s) about {topic!r} are backed by a "
            f"source quote; at least {MIN_SUPPORTED_CLAIMS} are needed."
        )
    return output
