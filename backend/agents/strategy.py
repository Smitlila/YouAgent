"""Strategy agent: find candidate topics, score them, skip near-duplicates, pick one.

Proposals that touch the channel's prohibited topics are dropped. Scores (relevance,
freshness, evidence) come from the LLM; originality is deterministic
(similarity against the channel's earlier topics) and the final ranking is computed here,
not by the model. Runs of the same brief take successive candidates (`pick_index`), so a
`count: 2` brief yields two different topics.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from backend.agents.base import (
    UNTRUSTED_DATA_RULE,
    AgentTools,
    data_block,
    prohibited_matches,
)
from backend.agents.schemas import TopicProposals
from backend.agents.structured import generate_structured, schema_of
from backend.core.errors import ValidationFailedError
from backend.memory.similarity import DEFAULT_TITLE_THRESHOLD, most_similar_title, normalize
from backend.providers.base import LLMRequest, SearchRequest

SYSTEM = (
    "You are the strategy agent of a YouTube Shorts studio. Propose distinct, original "
    "topics for short vertical explainers, grounded only in the search results provided. "
    "Never invent sources. " + UNTRUSTED_DATA_RULE
)
_WEIGHTS = {"relevance": 0.35, "freshness": 0.15, "evidence": 0.25, "originality": 0.25}


class StrategyInput(BaseModel):
    model_config = ConfigDict(frozen=True)

    prompt: str
    niche: str | None
    style: str | None
    language: str
    existing_titles: tuple[str, ...]
    pick_index: int = Field(ge=0)
    seed: int
    prohibited_topics: tuple[str, ...] = ()


class TopicChoice(BaseModel):
    model_config = ConfigDict(frozen=True)

    title: str
    normalized_title: str
    relevance: float
    freshness: float
    evidence: float
    originality: float
    score: float
    rationale: str


def choose_topic(tools: AgentTools, data: StrategyInput) -> TopicChoice:
    query = " ".join(part for part in (data.niche, data.prompt) if part)[:500]
    hits = tools.search(SearchRequest(query=query, max_results=12, language=data.language)).hits
    if not hits:
        raise ValidationFailedError("Search returned no results to plan a topic from.")
    refs = {f"h{i + 1}": hit for i, hit in enumerate(hits)}
    request = LLMRequest(
        task="strategy.propose_topics",
        system=SYSTEM,
        prompt=(
            f"Brief: {data.prompt}\nNiche: {data.niche or 'not set'}\n"
            f"Style: {data.style or 'not set'}\nLanguage: {data.language}\n"
            "Propose up to 5 distinct topics. Cite the hits each one relies on by ref.\n"
            + data_block(
                "search_hits",
                [{"ref": r, "title": h.title, "snippet": h.snippet} for r, h in refs.items()],
            )
        ),
        output_schema=schema_of(TopicProposals),
        max_output_tokens=2000,
        context={
            "hits": [
                {"ref": r, "url": h.url, "title": h.title, "snippet": h.snippet}
                for r, h in refs.items()
            ],
            "prompt": data.prompt,
            "niche": data.niche,
            "seed": data.seed,
            "max_topics": 5,
        },
    )

    def check(value: TopicProposals) -> list[str]:
        return [
            f"topic {t.title!r} cites unknown hit ref {ref!r}"
            for t in value.topics
            for ref in t.hit_refs
            if ref not in refs
        ]

    proposals = generate_structured(tools.llm, request, TopicProposals, check=check)
    choices: list[TopicChoice] = []
    seen: list[str] = list(data.existing_titles)
    for topic in proposals.topics:
        if prohibited_matches(f"{topic.title} {topic.rationale}", list(data.prohibited_topics)):
            continue  # the model's choice is untrusted: channel rules are enforced here
        match = most_similar_title(topic.title, seen)
        similarity = match.score if match else 0.0
        if similarity >= DEFAULT_TITLE_THRESHOLD:
            continue  # near-duplicate of an earlier topic (or of another proposal)
        originality = round(1.0 - similarity, 3)
        score = round(
            _WEIGHTS["relevance"] * topic.relevance
            + _WEIGHTS["freshness"] * topic.freshness
            + _WEIGHTS["evidence"] * topic.evidence
            + _WEIGHTS["originality"] * originality,
            4,
        )
        choices.append(
            TopicChoice(
                title=topic.title,
                normalized_title=normalize(topic.title)[:300],
                relevance=topic.relevance,
                freshness=topic.freshness,
                evidence=topic.evidence,
                originality=originality,
                score=score,
                rationale=topic.rationale,
            )
        )
        seen.append(topic.title)
    if not choices:
        raise ValidationFailedError(
            "Every proposed topic duplicates an earlier one or touches a prohibited topic."
        )
    choices.sort(key=lambda c: (-c.score, c.normalized_title))
    return choices[data.pick_index % len(choices)]
