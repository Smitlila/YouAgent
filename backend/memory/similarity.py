"""Basic near-duplicate detection: normalized text + 3-gram shingles + Jaccard (D-016).

Titles are compared as character 3-grams of the normalized text, which tolerate small
wording changes. It is deterministic and needs no model. The strategy agent uses it to skip
topics too close to the channel's earlier ones. M2b (QA originality) and M7 (memory) extend
it when they need to.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass

_NON_WORD = re.compile(r"[^\w\s]")
_SPACES = re.compile(r"\s+")
# fmt: off
_STOPWORDS = frozenset({
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "how", "in", "is", "it",
    "its", "of", "on", "or", "the", "this", "to", "was", "what", "why", "with",
})
# fmt: on
DEFAULT_TITLE_THRESHOLD = 0.6


def normalize(text: str) -> str:
    """Lowercase, strip accents and punctuation, drop stopwords, collapse spaces."""
    folded = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    cleaned = _SPACES.sub(" ", _NON_WORD.sub(" ", folded.lower())).strip()
    return " ".join(word for word in cleaned.split() if word not in _STOPWORDS)


def char_shingles(text: str, n: int = 3) -> frozenset[str]:
    normalized = normalize(text).replace(" ", "_")
    if len(normalized) <= n:
        return frozenset({normalized}) if normalized else frozenset()
    return frozenset(normalized[i : i + n] for i in range(len(normalized) - n + 1))


def jaccard[T](a: frozenset[T], b: frozenset[T]) -> float:
    if not a and not b:
        return 1.0
    return len(a & b) / len(a | b)


def title_similarity(a: str, b: str) -> float:
    if normalize(a) == normalize(b):
        return 1.0
    return jaccard(char_shingles(a), char_shingles(b))


@dataclass(frozen=True, slots=True)
class Match:
    candidate: str
    existing: str
    score: float


def most_similar_title(candidate: str, existing: Iterable[str]) -> Match | None:
    best: Match | None = None
    for other in existing:
        score = title_similarity(candidate, other)
        if best is None or score > best.score:
            best = Match(candidate=candidate, existing=other, score=score)
    return best
