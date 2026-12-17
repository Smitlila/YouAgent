"""Mock LLM: template-based structured output, deterministic per seed (ARCHITECTURE §8).

It reads the structured `context` of a request (the same facts the real prompt carries)
and returns JSON in the shape each agent task asks for. The wording varies with the seed,
so the two runs of a `count: 2` brief do not read identically. Usage is reported from text
lengths so budget accounting has realistic numbers, at a mock price of $0.
"""

from __future__ import annotations

import json
import random
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from backend.budget.pricing import PriceUnit
from backend.providers.base import (
    LLMRequest,
    LLMResult,
    ProviderCategory,
    ProviderError,
    ProviderErrorKind,
    ProviderJob,
    UsageReport,
)
from backend.providers.mock.common import MockAdapter, demo_corpus

_SENTENCE = re.compile(r"(?<=[.!?])\s+")

_HOOKS = (
    "What if a whole sea could talk in light and sound?",
    "Here is a place where nature keeps very strange hours.",
    "This tiny world hides one of the oddest tricks in the story.",
    "Imagine a moon where even the water has habits.",
)
_PAYOFFS = (
    "Follow for more stories from this imaginary moon.",
    "Which detail surprised you most? Tell me below.",
    "Remember: Tessaly is a made-up world, but its ideas are fun to explore.",
    "That is the hidden rhythm of an invented ocean world.",
)
_CONNECTORS = ("First,", "Next,", "Then,", "Also,", "On top of that,", "Finally,")
_FILLERS = (
    "Every detail here comes from the fictional Tessaly demo stories.",
    "Picture it slowly as you listen.",
    "It all fits together in a surprising way.",
)
_MOTIONS = ("zoom_in", "pan_right", "zoom_out", "pan_left")


def _tokens(text: str) -> int:
    return max(1, len(text) // 4)


def _rng(context: dict[str, Any], salt: str) -> random.Random:
    # Seeded randomness for wording variety only, never for security.
    return random.Random(f"{context.get('seed', 0)}:{salt}")  # noqa: S311  # nosec B311


def _propose_topics(context: dict[str, Any]) -> dict[str, Any]:
    corpus = demo_corpus()
    groups: dict[str, dict[str, Any]] = {}
    for hit in context["hits"]:
        located = corpus.topic_of(hit["url"])
        if located is None:
            continue
        key, title = located
        group = groups.setdefault(key, {"title": title, "refs": []})
        group["refs"].append(hit["ref"])
    rng = _rng(context, "topics")
    topics = []
    for group in groups.values():
        topics.append(
            {
                "title": group["title"],
                "rationale": (
                    f"{len(group['refs'])} demo sources cover this angle; it suits a short "
                    "visual explainer with a clear hook."
                ),
                "relevance": round(rng.uniform(0.6, 0.95), 2),
                "freshness": round(rng.uniform(0.4, 0.9), 2),
                "evidence": round(min(1.0, 0.3 * len(group["refs"])), 2),
                "hit_refs": group["refs"],
            }
        )
    return {"topics": topics[: int(context.get("max_topics", 5))]}


def _extract_claims(context: dict[str, Any]) -> dict[str, Any]:
    claims = []
    for source in context["sources"]:
        sentences = [s for s in _SENTENCE.split(source["content"]) if len(s.split()) >= 6]
        for sentence in sentences[:3]:
            claims.append(
                {
                    "text": sentence,
                    "source_ref": source["ref"],
                    "evidence_quote": sentence,
                    "confidence": 0.9,
                }
            )
    return {"claims": claims}


def _write_script(context: dict[str, Any]) -> dict[str, Any]:
    rng = _rng(context, "script")
    hook = rng.choice(_HOOKS)
    payoff = rng.choice(_PAYOFFS)
    target = int(context["target_words"])
    budget = target - len(hook.split()) - len(payoff.split())
    body_parts: list[str] = []
    used: list[str] = []
    for index, claim in enumerate(context["claims"]):
        sentence = f"{_CONNECTORS[min(index, len(_CONNECTORS) - 1)]} {claim['text']}"
        if body_parts and sum(len(p.split()) for p in body_parts) + len(sentence.split()) > budget:
            break
        body_parts.append(sentence)
        used.append(claim["ref"])
    filler = list(_FILLERS)
    while sum(len(p.split()) for p in body_parts) < budget * 0.85 and filler:
        body_parts.append(filler.pop(0))
    return {"hook": hook, "body": " ".join(body_parts), "payoff": payoff, "claim_refs": used}


def _plan_storyboard(context: dict[str, Any]) -> dict[str, Any]:
    sentences: list[str] = context["sentences"]
    allowed = set(context["allowed_asset_types"])
    max_videos = int(context.get("max_generated_video_scenes", 0))
    max_video_words = int(context.get("max_video_scene_words", 20))
    groups: list[list[str]] = []
    current: list[str] = []
    for sentence in sentences:
        current.append(sentence)
        if sum(len(s.split()) for s in current) >= 9:
            groups.append(current)
            current = []
    if current:
        if groups and sum(len(s.split()) for s in current) < 6:
            groups[-1].extend(current)
        else:
            groups.append(current)
    if len(groups) < 2 and len(sentences) >= 2:
        groups = [sentences[: len(sentences) // 2], sentences[len(sentences) // 2 :]]
    style = context.get("style") or "clean cinematic illustration"
    scenes = []
    videos = 0
    for index, group in enumerate(groups):
        narration = " ".join(group)
        refs = [c["ref"] for c in context["claims"] if c["text"] in narration]
        use_video = (
            "generated_video" in allowed
            and videos < max_videos
            and len(narration.split()) <= max_video_words
            and (index == 0 or index >= len(groups) // 2)
        )
        videos += use_video
        subject = group[0].rstrip(".!?")
        scenes.append(
            {
                "narration": narration,
                "visual_prompt": f"{style}: {subject}",
                "asset_type": "generated_video" if use_video else "animated_still",
                "motion": _MOTIONS[index % len(_MOTIONS)],
                "transition": "cut" if index == 0 else "crossfade",
                "claim_refs": refs[:10],
            }
        )
    return {"visual_style": style[:200], "scenes": scenes}


_TITLE_TEMPLATES = (
    "{topic}: the short version",
    "{topic}, explained in under a minute",
    "What makes {topic} so strange?",
    "{topic} in 60 seconds",
)


def _write_metadata(context: dict[str, Any]) -> dict[str, Any]:
    rng = _rng(context, "metadata")
    topic = " ".join(str(context["topic"]).split()).rstrip(".!?")
    title = rng.choice(_TITLE_TEMPLATES).format(topic=topic)
    if len(title) > 90:
        title = f"{topic[:80].rstrip()}, explained"
    sentences = _SENTENCE.split(" ".join(str(context["narration"]).split()))
    description = " ".join(sentences[:2])[:600]
    if len(description) < 20:
        description = f"A short, sourced look at {topic}."
    words = [w.strip(".,!?:;\"'").lower() for w in topic.split()]
    tags = [w for w in words if len(w) > 3][:6]
    niche = context.get("niche")
    if niche:
        tags.append(str(niche)[:40])
    tags += ["shorts", "explained"]
    return {"title": title, "description": description, "tags": list(dict.fromkeys(tags))[:12]}


_TASKS: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
    "strategy.propose_topics": _propose_topics,
    "research.extract_claims": _extract_claims,
    "script.write": _write_script,
    "storyboard.plan": _plan_storyboard,
    "qa.metadata": _write_metadata,
}


class MockLLM(MockAdapter):
    category = ProviderCategory.LLM

    def features(self) -> dict[str, Any]:
        return {"structured_output": True, "tasks": sorted(_TASKS)}

    def estimate_usage(self, request: LLMRequest) -> UsageReport:
        return UsageReport(
            quantities={
                PriceUnit.INPUT_TOKEN: _tokens(request.system) + _tokens(request.prompt),
                PriceUnit.OUTPUT_TOKEN: request.max_output_tokens,
            }
        )

    def submit(self, request: LLMRequest, *, idempotency_key: str) -> ProviderJob:
        return self.submit_job(idempotency_key)

    def fetch_result(self, request: LLMRequest, job: ProviderJob, *, workdir: Path) -> LLMResult:
        self.simulate_latency()
        handler = _TASKS.get(request.task)
        if handler is None:
            raise ProviderError(
                ProviderErrorKind.PERMANENT,
                f"the mock LLM has no template for task {request.task!r}",
                provider=self.name,
            )
        try:
            text = json.dumps(handler(request.context))
        except (KeyError, TypeError, ValueError) as exc:
            raise ProviderError(
                ProviderErrorKind.PERMANENT,
                f"the mock LLM could not build {request.task!r} from its context",
                provider=self.name,
            ) from exc
        return LLMResult(
            text=text,
            stop_reason="end_turn",
            usage=UsageReport(
                quantities={
                    PriceUnit.INPUT_TOKEN: _tokens(request.system) + _tokens(request.prompt),
                    PriceUnit.OUTPUT_TOKEN: _tokens(text),
                }
            ),
        )
