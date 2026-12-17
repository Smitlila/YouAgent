"""M2b units: publish metadata validation and hashing, QA/SEO checks, text similarity."""

from __future__ import annotations

import uuid
from dataclasses import replace
from typing import Any

import pytest
from pydantic import ValidationError

from backend.agents.qa_seo import (
    DISCLAIMER,
    AssetFact,
    ClaimFact,
    QAInput,
    _clean_tags,
    assess,
)
from backend.domain.enums import CheckStatus, QAVerdict
from backend.domain.metadata import PublishMetadataContent, metadata_sha256
from backend.memory.similarity import most_similar_text, text_similarity, word_shingles

CHANNEL = uuid.UUID(int=7)


def meta(**overrides: Any) -> PublishMetadataContent:
    values: dict[str, Any] = {
        "title": "Why octopuses have three hearts",
        "description": "Three hearts, blue blood.\n\n#Shorts",
        "tags": ("octopus", "biology"),
        "language": "en",
    }
    return PublishMetadataContent.model_validate(values | overrides)


# ---------------------------------------------------------------------------- metadata
def test_metadata_hash_changes_with_any_byte_and_with_the_channel() -> None:
    base = metadata_sha256(meta(), channel_id=CHANNEL)
    assert base == metadata_sha256(meta(), channel_id=CHANNEL)  # deterministic
    assert base != metadata_sha256(meta(title="Why octopuses have three hearts!"),
                                   channel_id=CHANNEL)  # fmt: skip
    assert base != metadata_sha256(meta(tags=("biology", "octopus")), channel_id=CHANNEL)
    assert base != metadata_sha256(meta(contains_synthetic_media=False), channel_id=CHANNEL)
    assert base != metadata_sha256(meta(), channel_id=uuid.UUID(int=8))


@pytest.mark.parametrize(
    "overrides",
    [
        {"title": ""},
        {"title": "x" * 101},
        {"title": "line\nbreak"},
        {"title": "a <b> tag"},
        {"description": "bell \x07"},
        {"description": "<script>"},
        {"description": "é" * 2501},  # 5002 bytes
        {"tags": ("a,b",)},
        {"tags": ("dup", "DUP")},
        {"tags": ("",)},
        {"tags": tuple(f"t{i}" for i in range(31))},
        {"tags": tuple("x" * 60 for _ in range(9))},  # > 500 characters in total
        {"language": "english"},
        {"unknown": 1},
    ],
)
def test_metadata_limits_are_enforced(overrides: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        meta(**overrides)


def test_metadata_strips_whitespace_and_tags() -> None:
    content = meta(title="  Spaced  ", tags=(" a ", "b"))
    assert content.title == "Spaced"
    assert content.tags == ("a", "b")


def test_clean_tags_drops_invalid_duplicate_and_overlong_tags() -> None:
    tags = _clean_tags(["Space", "space", "a,b", "<x>", "", "  moon  ", *["y" * 60] * 1,
                        *[f"tag{i}" for i in range(40)]])  # fmt: skip
    assert tags[:4] == ("Space", "a b", "x", "moon")
    assert len(tags) <= 30
    assert len({t.lower() for t in tags}) == len(tags)
    assert sum(len(t) for t in tags) <= 500
    meta(tags=tags)  # always valid


# ---------------------------------------------------------------------------------- QA
def facts(**overrides: Any) -> dict[str, Any]:
    video = {"codec_name": "h264", "profile": "High", "pix_fmt": "yuv420p", "width": 1080,
             "height": 1920, "frame_rate": 30.0, "duration_s": 42.0}  # fmt: skip
    audio = {"codec_name": "aac", "sample_rate": 48000, "duration_s": 42.02}
    base: dict[str, Any] = {
        "final": {"duration_s": 42.0, "video": video, "audio": audio},
        "loudness": {"integrated_lufs": -14.1, "true_peak_dbtp": -2.0},
        "frames": [{"time_ms": 1000, "blank": False}, {"time_ms": 9000, "blank": False}],
        "captions": {"cues": 20, "safe_zone_violations": []},
    }
    for key, value in overrides.items():
        section, _, field = key.partition("__")
        if field:
            sub, _, leaf = field.partition("__")
            if leaf:
                base[section][sub][leaf] = value
            else:
                base[section][sub] = value
        else:
            base[section] = value
    return base


def qa_input(**overrides: Any) -> QAInput:
    data = QAInput(
        render_sha256="r" * 64, metadata_sha256="m" * 64, render_facts=facts(),
        target_seconds=45, loudness_target_lufs=-14.0, loudness_tolerance_lu=1.0,
        true_peak_max_dbtp=-1.0,
        narration="Octopuses have three hearts and blue blood that carries copper.",
        script_claims=(ClaimFact("c1", supported=True, sources=2),),
        other_scripts=(("s0", "Honey never spoils because of its low water content."),),
        other_titles=("Honey never spoils",), prohibited_topics=("gambling",),
        metadata=meta().model_dump(mode="json"),
        assets=(AssetFact("a1", "image", "local", "CC0", synthetic=True),),
    )  # fmt: skip
    return replace(data, **overrides)


def statuses(report: Any) -> dict[str, CheckStatus]:
    return {c.id: c.status for c in report.checks}


def test_a_clean_render_passes_with_the_disclaimer_and_hashes() -> None:
    report = assess(qa_input())
    assert report.verdict == QAVerdict.PASS, [c for c in report.checks if c.status != "pass"]
    assert report.disclaimer == DISCLAIMER
    assert "not a guarantee" in report.disclaimer
    assert (report.render_sha256, report.metadata_sha256) == ("r" * 64, "m" * 64)
    assert report.failed == []


@pytest.mark.parametrize(
    ("render_facts", "check"),
    [
        (facts(final__video__profile="Main"), "video_codec"),
        (facts(final__video__pix_fmt="yuv444p"), "pixel_format"),
        (facts(final__video__width=720), "resolution"),
        (facts(final__video__frame_rate=25.0), "frame_rate"),
        (facts(final__audio__sample_rate=44100), "audio_format"),
        (facts(final__duration_s=200.0), "duration_limit"),
        (facts(loudness={"integrated_lufs": -18.0, "true_peak_dbtp": -2.0}), "loudness"),
        (facts(loudness={"integrated_lufs": -14.0, "true_peak_dbtp": -0.2}), "true_peak"),
        (facts(captions={"safe_zone_violations": ["cue 3"]}), "caption_safe_zone"),
        (facts(loudness={}), "loudness"),
    ],
)
def test_technical_failures_fail_the_review(render_facts: dict[str, Any], check: str) -> None:
    report = assess(qa_input(render_facts=render_facts))
    assert statuses(report)[check] == CheckStatus.FAIL
    assert report.verdict == QAVerdict.FAIL


@pytest.mark.parametrize(
    ("overrides", "check"),
    [
        ({"render_facts": facts(final__duration_s=80.0)}, "duration_target"),
        ({"render_facts": facts(final__audio__duration_s=43.0)}, "av_sync"),
        ({"render_facts": facts(frames=[{"time_ms": 1, "blank": True}])}, "sampled_frames"),
        ({"render_facts": facts(frames=[])}, "sampled_frames"),
        ({"script_claims": ()}, "claims_present"),
        ({"other_titles": ("Why octopuses have three hearts",)}, "title_similarity"),
        ({"narration": "This cure is guaranteed to work."}, "sensitive_wording"),
        ({"assets": (AssetFact("a", "image", "mock", "CC0", synthetic=True),)}, "mock_media"),
    ],
)
def test_soft_problems_only_warn(overrides: dict[str, Any], check: str) -> None:
    report = assess(qa_input(**overrides))
    assert statuses(report)[check] == CheckStatus.WARN
    assert report.verdict == QAVerdict.WARN


@pytest.mark.parametrize(
    ("overrides", "check"),
    [
        ({"script_claims": (ClaimFact("c", supported=False, sources=1),)}, "claims_supported"),
        ({"script_claims": (ClaimFact("c", supported=True, sources=0),)}, "claims_sourced"),
        ({"narration": "Try online gambling tonight."}, "prohibited_topics"),
        ({"metadata": meta(contains_synthetic_media=False).model_dump(mode="json")},
         "synthetic_disclosure"),
        ({"assets": (AssetFact("a", "image", "local", None, synthetic=True),)},
         "asset_licenses"),
        ({"metadata": {"title": "", "language": "en"}}, "metadata_valid"),
    ],
)  # fmt: skip
def test_policy_and_evidence_failures(overrides: dict[str, Any], check: str) -> None:
    report = assess(qa_input(**overrides))
    assert statuses(report)[check] == CheckStatus.FAIL
    assert report.verdict == QAVerdict.FAIL


def test_repetitive_scripts_warn_then_fail() -> None:
    narration = qa_input().narration
    near = narration.replace("copper", "copper ions")
    assert statuses(assess(qa_input(other_scripts=(("s1", narration),))))[
        "script_similarity"] == CheckStatus.FAIL  # fmt: skip
    mid = " ".join(narration.split()[:7]) + " and many other surprising things about the sea."
    status = statuses(assess(qa_input(other_scripts=(("s1", mid),))))["script_similarity"]
    assert status in {CheckStatus.WARN, CheckStatus.PASS}
    assert text_similarity(narration, near) >= 0.5


# -------------------------------------------------------------------------- similarity
def test_word_shingles_and_similarity() -> None:
    assert word_shingles("One two") == frozenset({("one", "two")})
    assert text_similarity("a b c d", "a b c d") == 1.0
    assert text_similarity("a b c d", "w x y z") == 0.0
    others = [("x", "lorem ipsum dolor"), ("y", "the quick brown fox")]
    match = most_similar_text("the quick brown fox jumps", others)
    assert match is not None
    assert match.other_id == "y"
    assert most_similar_text("anything", []) is None
