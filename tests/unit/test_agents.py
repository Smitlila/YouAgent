"""Agent building blocks: structured output and repair, brief parsing, similarity, re-timing."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime

import pytest
from pydantic import BaseModel, Field

from backend.agents.brief_parser import BriefDefaults, parse_brief
from backend.agents.media import MIN_SCENE_MS, clip_request, retime_scenes
from backend.agents.research import _quote_supports
from backend.agents.structured import (
    MAX_REPAIRS,
    LLMOutputInvalidError,
    generate_structured,
    parse_and_validate,
)
from backend.core.errors import ValidationFailedError
from backend.memory.similarity import (
    most_similar_title,
    normalize,
    title_similarity,
)
from backend.providers.base import LLMRequest, LLMResult, UsageReport, WordTiming


# --------------------------------------------------------------- structured output
class Pick(BaseModel):
    title: str = Field(min_length=3)
    score: int = Field(ge=0, le=10)


class ScriptedLLM:
    """A test double that replays canned replies and records every request."""

    def __init__(self, *replies: str) -> None:
        self.replies = list(replies)
        self.requests: list[LLMRequest] = []

    def __call__(self, request: LLMRequest) -> LLMResult:
        self.requests.append(request)
        return LLMResult(
            text=self.replies.pop(0), stop_reason="end_turn", usage=UsageReport(quantities={})
        )


REQUEST = LLMRequest(task="test.pick", system="s", prompt="Pick one.", output_schema={},
                     max_output_tokens=100)  # fmt: skip
VALID = json.dumps({"title": "Octopus brains", "score": 7})


def test_valid_output_needs_no_repair() -> None:
    llm = ScriptedLLM(f"```json\n{VALID}\n```")
    assert generate_structured(llm, REQUEST, Pick) == Pick(title="Octopus brains", score=7)
    assert len(llm.requests) == 1


def test_invalid_json_is_repaired_and_the_errors_are_sent_back() -> None:
    llm = ScriptedLLM("not json", '{"title": "Hi", "score": 99}', VALID)
    assert generate_structured(llm, REQUEST, Pick).score == 7
    assert len(llm.requests) == 3
    assert "not valid JSON" in llm.requests[1].prompt
    assert "<previous_reply>\nnot json\n</previous_reply>" in llm.requests[1].prompt
    assert "score" in llm.requests[2].prompt
    assert "title" in llm.requests[2].prompt


def test_output_still_invalid_after_two_repairs_fails_the_step_clearly() -> None:
    llm = ScriptedLLM("nope", "{}", "[1, 2]", VALID)
    with pytest.raises(LLMOutputInvalidError) as raised:
        generate_structured(llm, REQUEST, Pick)
    assert MAX_REPAIRS == 2
    assert len(llm.requests) == 3  # one call plus two repairs, never a fourth
    error = raised.value
    assert isinstance(error, ValidationFailedError)
    assert error.attempts == 3
    assert error.task == "test.pick"
    assert "invalid output for 'test.pick' 3 times" in str(error)


def test_semantic_checks_count_as_invalid_output() -> None:
    def no_octopus(value: Pick) -> list[str]:
        return ["title: octopus topics are banned"] if "octopus" in value.title.lower() else []

    llm = ScriptedLLM(VALID, json.dumps({"title": "Squid ink", "score": 3}))
    assert generate_structured(llm, REQUEST, Pick, check=no_octopus).title == "Squid ink"
    assert "octopus topics are banned" in llm.requests[1].prompt


def test_oversized_output_is_rejected_without_parsing() -> None:
    value, errors = parse_and_validate("x" * 200_001, Pick)
    assert value is None
    assert "too long" in errors[0]


# ------------------------------------------------------------------- brief parser
DEFAULTS = BriefDefaults(niche="science", language="en", target_seconds=45, style=None,
                         timezone="Europe/London")  # fmt: skip
NOW = datetime(2026, 12, 16, 15, 0, tzinfo=UTC)  # a Wednesday


def test_the_spec_example_brief() -> None:
    parsed = parse_brief(
        "Create two original science Shorts for tomorrow, using a cinematic style "
        "and a $5 total cap.", defaults=DEFAULTS, now=NOW,
    )  # fmt: skip
    assert (parsed.count, parsed.niche, parsed.style) == (2, "science", "cinematic")
    assert parsed.budget_limit_micro_usd == 5_000_000
    assert parsed.deadline == datetime(2026, 12, 17, 23, 59, 59, tzinfo=UTC)
    assert set(parsed.defaults_used) == {"target_seconds", "language"}
    brief = parsed.to_brief(uuid.uuid4())
    assert brief.count == 2
    assert brief.approval_policy.spend_auto_approve_micro_usd == 0


@pytest.mark.parametrize(
    ("prompt", "field", "expected"),
    [
        ("3 quick history videos", "niche", "history"),
        ("Make a 30-second short about deep sea creatures", "niche", "deep sea creatures"),
        ("Make a 30-second short about deep sea creatures", "target_seconds", 30),
        ("One minute video on volcanoes", "target_seconds", 60),
        ("A short about bees in Spanish", "language", "es"),
        ("A short about bees, budget of $2.50", "budget_limit_micro_usd", 2_500_000),
        ("A short about bees under $0.75", "budget_limit_micro_usd", 750_000),
        ("A short about bees by Friday", "deadline",
         datetime(2026, 12, 18, 23, 59, 59, tzinfo=UTC)),
        ("A short about bees by Wednesday", "deadline",
         datetime(2026, 12, 23, 23, 59, 59, tzinfo=UTC)),  # next week, not today
        ("A short about bees in 3 days", "deadline",
         datetime(2026, 12, 19, 23, 59, 59, tzinfo=UTC)),
        ("Something nice", "niche", "science"),
        ("Something nice", "count", 1),
    ],
)  # fmt: skip
def test_brief_fields(prompt: str, field: str, expected: object) -> None:
    assert getattr(parse_brief(prompt, defaults=DEFAULTS, now=NOW), field) == expected


def test_explicit_topic_beats_the_channel_default_niche() -> None:
    parsed = parse_brief("Make a short about octopus camouflage", defaults=DEFAULTS, now=NOW)
    assert parsed.niche == "octopus camouflage"
    assert "niche" not in parsed.defaults_used


@pytest.mark.parametrize(
    "prompt", ["hi", "x" * 2001, "Make 12 science shorts", "A 10-second short on ants"]
)
def test_invalid_briefs_are_rejected(prompt: str) -> None:
    with pytest.raises(ValidationFailedError):
        parse_brief(prompt, defaults=DEFAULTS, now=NOW)


# --------------------------------------------------------------------- similarity
def test_normalize_folds_case_accents_punctuation_and_stopwords() -> None:
    assert normalize("The Café's   Secret!") == "cafe s secret"


def test_title_similarity() -> None:
    assert title_similarity("Why octopuses have 3 hearts", "why Octopuses have 3 hearts!") == 1.0
    near = "Why do octopuses have three hearts?"
    assert title_similarity("Why octopuses have three hearts", near) >= 0.6
    assert title_similarity("Why octopuses have three hearts", "The physics of soap bubbles") < 0.2
    assert most_similar_title(near, []) is None
    match = most_similar_title(near, ["Soap bubbles", "Why octopuses have three hearts"])
    assert match is not None
    assert match.existing == "Why octopuses have three hearts"


# ---------------------------------------------------------------------- re-timing
def _words(text: str, step_ms: int = 400) -> list[WordTiming]:
    return [WordTiming(text=w, start_ms=i * step_ms, end_ms=i * step_ms + 350)
            for i, w in enumerate(text.split())]  # fmt: skip


def test_retiming_follows_the_aligned_words_and_sums_to_the_audio() -> None:
    scenes = ["Octopuses have three hearts.", "Two pump blood to the gills.", "One feeds the body."]
    words = _words(" ".join(scenes))
    timings = retime_scenes(scenes, words, audio_duration_ms=6_000)
    assert [t.start_ms for t in timings] == [0, 1_600, 4_000]
    assert sum(t.duration_ms for t in timings) == 6_000


def test_retiming_survives_words_the_aligner_heard_differently() -> None:
    scenes = ["The 3 hearts beat.", "Gills need oxygen."]
    heard = _words("The three hearts beat gills need oxygen")  # "3" was spoken as "three"
    timings = retime_scenes(scenes, heard, audio_duration_ms=3_000)
    assert timings[1].start_ms == 1_600  # anchored on the matching word "gills"
    assert sum(t.duration_ms for t in timings) == 3_000


def test_retiming_keeps_every_scene_at_least_the_minimum_length() -> None:
    scenes = ["One.", "Two.", "Three."]
    words = [WordTiming(text=w, start_ms=0, end_ms=10) for w in ("one", "two", "three")]
    timings = retime_scenes(scenes, words, audio_duration_ms=2_000)
    assert all(t.duration_ms >= MIN_SCENE_MS for t in timings)
    assert retime_scenes([], words, 2_000) == []


def test_clip_length_is_rounded_up_and_capped() -> None:
    def seconds(ms: int) -> int:
        return clip_request(
            visual_prompt="v",
            first_frame_path=__import__("pathlib").Path("f"),
            duration_ms=ms,
            run_seed=1,
            scene_index=0,
            motion="static",
        ).duration_s

    assert (seconds(1), seconds(4_001), seconds(60_000)) == (1, 5, 10)


# ----------------------------------------------------------------- evidence quotes
@pytest.mark.parametrize(
    ("quote", "supported"),
    [
        ("Each glass jelly carries about four hundred", True),
        ("EACH  glass jelly\ncarries", True),  # whitespace and case are folded
        ("     ", False),  # blank quotes support nothing
        ("glass", False),  # nor do fragments
        ("Each glass jelly carries five hundred", False),  # not in the source
    ],
)
def test_claims_need_a_real_quote_from_their_source(quote: str, supported: bool) -> None:
    source = "The glass jellies drift. Each glass jelly carries about four hundred light cells."
    assert _quote_supports(quote, source) is supported
