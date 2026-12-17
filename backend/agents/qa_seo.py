"""Quality and SEO agent (spec §04): publishing metadata, then a review report.

1. **Metadata:** the LLM proposes a title, description and tags (structured output,
   validated, at most 2 repairs). Code then appends the source list, the AI-content
   disclosure and `#Shorts`, and validates the result against YouTube's limits. The model
   never decides the disclosure flag: `contains_synthetic_media` is set by code.
2. **Review:** deterministic checks with a stable ID, a category, a status and a message:
   technical output (ffprobe, loudness, sampled frames, caption safe zone), evidence
   (every claim the script uses is supported and sourced), originality (similarity to the
   channel's earlier scripts and titles), policy (prohibited topics, disclosure, licences,
   sensitive wording, mock media) and metadata validity. Any `fail` makes the verdict
   `fail` (the run is blocked for the owner); any `warn` makes it `warn`.

Automated checks are not a guarantee: the report always carries that disclaimer.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, ValidationError

from backend.agents.base import UNTRUSTED_DATA_RULE, AgentTools, data_block, prohibited_matches
from backend.agents.schemas import MetadataProposal
from backend.agents.structured import generate_structured, schema_of
from backend.domain.enums import CheckStatus, QAVerdict
from backend.domain.metadata import (
    MAX_DESCRIPTION_BYTES,
    MAX_TAGS,
    MAX_TAGS_TOTAL_CHARS,
    PublishMetadataContent,
    tags_length,
)
from backend.memory.similarity import most_similar_text, title_similarity
from backend.providers.base import LLMRequest

QA_REPORT_SCHEMA_VERSION = 1
DISCLAIMER = (
    "Automated checks are not a guarantee of copyright, policy or factual compliance. "
    "A person must review this video before it is published."
)
DISCLOSURE_LINE = "This video uses AI-generated visuals and narration."
SYSTEM = (
    "You are the SEO editor of a YouTube Shorts studio. Write an honest, specific title "
    "(no clickbait, no ALL CAPS, no angle brackets), a short description of what the video "
    "says, and a few relevant tags. Do not promise outcomes or invent facts. " + UNTRUSTED_DATA_RULE
)
SCRIPT_SIMILARITY_WARN = 0.5
SCRIPT_SIMILARITY_FAIL = 0.85
TITLE_SIMILARITY_WARN = 0.6
AV_SYNC_TOLERANCE_S = 0.1
SHORTS_MAX_SECONDS = 180
# Wording that needs a human look in a factual Short (warn only, never auto-fixed).
SENSITIVE_TERMS = (
    "cure", "cures", "guaranteed", "guarantee", "miracle", "risk-free", "get rich",
    "investment advice", "diagnose", "100% proven",
)  # fmt: skip


# --------------------------------------------------------------------------- metadata
class SourceRef(BaseModel):
    model_config = ConfigDict(frozen=True)

    title: str
    url: str


class MetadataInput(BaseModel):
    model_config = ConfigDict(frozen=True)

    topic: str
    narration: str
    language: str
    niche: str | None
    style: str | None
    sources: tuple[SourceRef, ...]
    prohibited_topics: tuple[str, ...]
    seed: int


def _description(body: str, sources: Sequence[SourceRef]) -> str:
    """Body + sources + disclosure + #Shorts, trimmed to fit YouTube's byte limit."""
    tail = f"\n\n{DISCLOSURE_LINE}\n\n#Shorts"
    lines = [f"- {s.title[:120]}: {s.url[:300]}" for s in sources]
    while True:
        sources_block = ("\n\nSources:\n" + "\n".join(lines)) if lines else ""
        text = body.strip() + sources_block + tail
        if len(text.encode("utf-8")) <= MAX_DESCRIPTION_BYTES or not lines:
            return text
        lines.pop()


def _clean_tags(tags: Sequence[str]) -> tuple[str, ...]:
    seen: dict[str, str] = {}
    for tag in tags:
        cleaned = " ".join(re.sub(r"[,<>\x00-\x1f\x7f]", " ", tag).split())[:60]
        if cleaned and cleaned.lower() not in seen:
            seen[cleaned.lower()] = cleaned
    kept: list[str] = []
    for tag in seen.values():
        if len(kept) < MAX_TAGS and tags_length((*kept, tag)) <= MAX_TAGS_TOTAL_CHARS:
            kept.append(tag)
    return tuple(kept)


def write_metadata(tools: AgentTools, data: MetadataInput) -> PublishMetadataContent:
    request = LLMRequest(
        task="qa.metadata",
        system=SYSTEM,
        prompt=(
            f"Language: {data.language}. Niche: {data.niche or 'not set'}.\n"
            + data_block("topic", data.topic)
            + "\n"
            + data_block("narration", data.narration)
        ),
        output_schema=schema_of(MetadataProposal),
        max_output_tokens=800,
        context={
            "topic": data.topic,
            "narration": data.narration,
            "niche": data.niche,
            "style": data.style,
            "seed": data.seed,
        },
    )

    def check(value: MetadataProposal) -> list[str]:
        problems: list[str] = []
        text = f"{value.title} {value.description} {' '.join(value.tags)}"
        if re.search(r"[<>]", text):
            problems.append("angle brackets are not allowed")
        if value.title.isupper():
            problems.append("the title must not be all capitals")
        hits = prohibited_matches(text, list(data.prohibited_topics))
        if hits:
            problems.append(f"mentions prohibited topics: {', '.join(hits)}")
        return problems

    proposal = generate_structured(tools.llm, request, MetadataProposal, check=check)
    return PublishMetadataContent(
        title=" ".join(proposal.title.split()),
        description=_description(proposal.description, data.sources),
        tags=_clean_tags(proposal.tags),
        language=data.language,
        contains_synthetic_media=True,
    )


# ----------------------------------------------------------------------------- review
class Check(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    category: str
    status: CheckStatus
    message: str
    details: dict[str, Any] = {}


class QAReport(BaseModel):
    model_config = ConfigDict(frozen=True)

    schema_version: int = QA_REPORT_SCHEMA_VERSION
    verdict: QAVerdict
    checks: tuple[Check, ...]
    disclaimer: str = DISCLAIMER
    render_sha256: str
    metadata_sha256: str

    @property
    def failed(self) -> list[Check]:
        return [c for c in self.checks if c.status == CheckStatus.FAIL]


@dataclass(frozen=True, slots=True)
class ClaimFact:
    claim_id: str
    supported: bool
    sources: int


@dataclass(frozen=True, slots=True)
class AssetFact:
    asset_id: str
    kind: str
    tier: str
    license: str | None
    synthetic: bool


@dataclass(frozen=True, slots=True)
class QAInput:
    render_sha256: str
    metadata_sha256: str
    render_facts: dict[str, Any]  # render.probe: probes, loudness, frames, captions
    target_seconds: int
    loudness_target_lufs: float
    loudness_tolerance_lu: float
    true_peak_max_dbtp: float
    narration: str
    script_claims: tuple[ClaimFact, ...]
    other_scripts: tuple[tuple[str, str], ...]  # (script id, narration) on this channel
    other_titles: tuple[str, ...]
    prohibited_topics: tuple[str, ...]
    metadata: dict[str, Any]  # PublishMetadataContent fields
    assets: tuple[AssetFact, ...]


def _check(
    id_: str, category: str, ok: bool, good: str, bad: str, *,
    level: CheckStatus = CheckStatus.FAIL, **details: Any,
) -> Check:  # fmt: skip
    status = CheckStatus.PASS if ok else level
    return Check(id=id_, category=category, status=status, message=good if ok else bad,
                 details=details)  # fmt: skip


def _technical(data: QAInput) -> list[Check]:
    facts = data.render_facts
    video = (facts.get("final") or {}).get("video") or {}
    sound = (facts.get("final") or {}).get("audio") or {}
    duration = float((facts.get("final") or {}).get("duration_s") or 0)
    loud = facts.get("loudness") or {}
    low = max(15, data.target_seconds - 15)
    high = data.target_seconds + 15
    integrated = float(loud.get("integrated_lufs", float("-inf")))
    peak = float(loud.get("true_peak_dbtp", float("inf")))
    frames = facts.get("frames") or []
    blank = [f["time_ms"] for f in frames if f.get("blank")]
    violations = (facts.get("captions") or {}).get("safe_zone_violations") or []
    drift = abs(float(video.get("duration_s") or 0) - float(sound.get("duration_s") or 0))
    return [
        _check("video_codec", "technical",
               video.get("codec_name") == "h264" and video.get("profile") == "High",
               "H.264 High profile.", "The video is not H.264 High profile.",
               codec=video.get("codec_name"), profile=video.get("profile")),
        _check("pixel_format", "technical", video.get("pix_fmt") == "yuv420p",
               "yuv420p.", "The pixel format is not yuv420p.", pix_fmt=video.get("pix_fmt")),
        _check("resolution", "technical",
               (video.get("width"), video.get("height")) == (1080, 1920),
               "1080x1920 (9:16).", "The resolution is not 1080x1920.",
               width=video.get("width"), height=video.get("height")),
        _check("frame_rate", "technical", abs(float(video.get("frame_rate") or 0) - 30) < 0.01,
               "30 fps.", "The frame rate is not 30 fps.", fps=video.get("frame_rate")),
        _check("audio_format", "technical",
               sound.get("codec_name") == "aac" and sound.get("sample_rate") == 48000,
               "AAC at 48 kHz.", "The audio is not AAC at 48 kHz.",
               codec=sound.get("codec_name"), sample_rate=sound.get("sample_rate")),
        _check("duration_limit", "technical", 5 <= duration <= SHORTS_MAX_SECONDS,
               f"{duration:.1f} s, within the Shorts limit.",
               f"{duration:.1f} s is outside 5-{SHORTS_MAX_SECONDS} s.", duration_s=duration),
        _check("duration_target", "technical", low <= duration <= high,
               f"{duration:.1f} s, within the {low}-{high} s target.",
               f"{duration:.1f} s is outside the {low}-{high} s target.",
               level=CheckStatus.WARN, duration_s=duration),
        _check("loudness", "technical",
               abs(integrated - data.loudness_target_lufs) <= data.loudness_tolerance_lu,
               f"Integrated loudness {integrated:.1f} LUFS.",
               f"Integrated loudness {integrated:.1f} LUFS is outside "
               f"{data.loudness_target_lufs} ± {data.loudness_tolerance_lu} LUFS.",
               integrated_lufs=integrated),
        _check("true_peak", "technical", peak <= data.true_peak_max_dbtp,
               f"True peak {peak:.1f} dBTP.",
               f"True peak {peak:.1f} dBTP is above {data.true_peak_max_dbtp} dBTP.",
               true_peak_dbtp=peak),
        _check("av_sync", "technical", drift <= AV_SYNC_TOLERANCE_S,
               "Audio and video have the same length.",
               f"Audio and video lengths differ by {drift:.2f} s.",
               level=CheckStatus.WARN, drift_s=round(drift, 3)),
        _check("sampled_frames", "technical", bool(frames) and not blank,
               f"{len(frames)} sampled frames have visible content.",
               "Some sampled frames look blank." if frames else "No frames were sampled.",
               level=CheckStatus.WARN, blank_at_ms=blank),
        _check("caption_safe_zone", "technical", not violations,
               "Every caption is inside the Shorts safe zone.",
               "Some captions leave the Shorts safe zone.", violations=violations[:10]),
    ]  # fmt: skip


def _evidence(data: QAInput) -> list[Check]:
    unsupported = [c.claim_id for c in data.script_claims if not c.supported]
    unsourced = [c.claim_id for c in data.script_claims if c.sources == 0]
    return [
        _check("claims_supported", "evidence", not unsupported,
               f"All {len(data.script_claims)} claims in the script are supported.",
               "The script uses claims that are not supported by their source.",
               unsupported=unsupported),
        _check("claims_sourced", "evidence", not unsourced,
               "Every claim has at least one source.", "Some claims have no source.",
               unsourced=unsourced),
        _check("claims_present", "evidence", bool(data.script_claims),
               "The script is built on sourced claims.",
               "The script references no sourced claims.", level=CheckStatus.WARN),
    ]  # fmt: skip


def _originality(data: QAInput) -> list[Check]:
    match = most_similar_text(data.narration, data.other_scripts)
    score = match.score if match else 0.0
    if score >= SCRIPT_SIMILARITY_FAIL:
        status = CheckStatus.FAIL
    elif score >= SCRIPT_SIMILARITY_WARN:
        status = CheckStatus.WARN
    else:
        status = CheckStatus.PASS
    script_check = Check(
        id="script_similarity", category="originality", status=status,
        message=(f"Most similar earlier script: {score:.2f} (word 3-gram overlap)."
                 if status == CheckStatus.PASS
                 else f"The script is very similar ({score:.2f}) to an earlier script on "
                 "this channel (repetitive content)."),
        details={"score": round(score, 3), "script_id": match.other_id if match else None},
    )  # fmt: skip
    title = str(data.metadata.get("title", ""))
    best = max((title_similarity(title, other) for other in data.other_titles), default=0.0)
    title_check = _check(
        "title_similarity", "originality", best < TITLE_SIMILARITY_WARN,
        "The title is distinct from earlier titles.",
        f"The title is very similar ({best:.2f}) to an earlier title on this channel.",
        level=CheckStatus.WARN, score=round(best, 3),
    )  # fmt: skip
    return [script_check, title_check]


def _policy(data: QAInput) -> list[Check]:
    meta_text = " ".join(
        [str(data.metadata.get("title", "")), str(data.metadata.get("description", "")),
         *map(str, data.metadata.get("tags", ()))]
    )  # fmt: skip
    hits = sorted(set(prohibited_matches(f"{data.narration} {meta_text}",
                                         list(data.prohibited_topics))))  # fmt: skip
    synthetic = any(a.synthetic for a in data.assets)
    unlicensed = [a.asset_id for a in data.assets if not a.license]
    mock = sorted({a.kind for a in data.assets if a.tier == "mock"})
    lowered = f"{data.narration} {meta_text}".lower()
    sensitive = [t for t in SENSITIVE_TERMS if re.search(rf"(?<!\w){re.escape(t)}(?!\w)", lowered)]
    disclosed = bool(data.metadata.get("contains_synthetic_media"))
    return [
        _check("prohibited_topics", "policy", not hits,
               "No prohibited topics found.", "The video mentions prohibited topics.",
               topics=hits),
        _check("synthetic_disclosure", "policy", disclosed or not synthetic,
               "Synthetic media is disclosed (containsSyntheticMedia).",
               "The video contains AI-generated media but is not marked as synthetic.",
               synthetic=synthetic),
        _check("asset_licenses", "policy", not unlicensed,
               "Every input asset has a recorded licence.",
               "Some input assets have no recorded licence.", asset_ids=unlicensed),
        _check("sensitive_wording", "policy", not sensitive,
               "No sensitive claims wording found.",
               "Sensitive wording needs a human look: " + ", ".join(sensitive) + ".",
               level=CheckStatus.WARN, terms=sensitive),
        _check("mock_media", "policy", not mock,
               "No mock media.",
               "This render uses mock providers (" + ", ".join(mock) + "). It is a test "
               "render, not publishable content.", level=CheckStatus.WARN, kinds=mock),
    ]  # fmt: skip


def _metadata(data: QAInput) -> list[Check]:
    try:
        PublishMetadataContent.model_validate(data.metadata)
    except ValidationError as exc:
        problems = [str(e.get("msg")) for e in exc.errors()][:5]
        return [Check(id="metadata_valid", category="metadata", status=CheckStatus.FAIL,
                      message="The metadata breaks YouTube's limits: " + "; ".join(problems),
                      details={"problems": problems})]  # fmt: skip
    return [Check(id="metadata_valid", category="metadata", status=CheckStatus.PASS,
                  message="Title, description and tags are within YouTube's limits.")]  # fmt: skip


def assess(data: QAInput) -> QAReport:
    checks = [
        *_technical(data), *_evidence(data), *_originality(data), *_policy(data),
        *_metadata(data),
    ]  # fmt: skip
    statuses = {c.status for c in checks}
    if CheckStatus.FAIL in statuses:
        verdict = QAVerdict.FAIL
    elif CheckStatus.WARN in statuses:
        verdict = QAVerdict.WARN
    else:
        verdict = QAVerdict.PASS
    return QAReport(
        verdict=verdict, checks=tuple(checks), render_sha256=data.render_sha256,
        metadata_sha256=data.metadata_sha256,
    )  # fmt: skip
