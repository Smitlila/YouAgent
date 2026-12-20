"""Rendering and quality review steps of the pipeline (M2b, D-042..D-045).

- `render_step`: builds the deterministic timeline from the database (re-timed scenes,
  asset hashes, aligned words), claims one render per exact set of inputs, renders it
  with the FFmpeg editor and stores every output with its SHA-256. Idempotent: a ready
  render for the same inputs is reused; an interrupted one is rendered again from scratch
  (the editor is deterministic, so nothing paid is repeated).
- `qa_step`: writes publishing metadata when none fits the current script (agent-written
  metadata follows the script; the owner's own metadata is kept), then assesses the render
  and stores the report on it. The run's next status is decided by the review gate node.
"""

from __future__ import annotations

import json
import math
import uuid
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.agents import qa_seo
from backend.agents.base import AgentTools
from backend.agents.script import full_narration
from backend.core.errors import ValidationFailedError
from backend.core.settings import Settings
from backend.db.models import (
    Asset,
    Brief,
    ChannelProfile,
    Claim,
    ClaimSource,
    PublishMetadata,
    Render,
    Scene,
    Script,
    Source,
    Storyboard,
    Topic,
    WorkflowRun,
)
from backend.domain.enums import (
    AssetKind,
    AssetStatus,
    ClaimStatus,
    ContentAuthor,
    ProviderTier,
    RenderKind,
    RenderStatus,
)
from backend.domain.metadata import PublishMetadataContent, metadata_sha256
from backend.editing import audio, captions
from backend.editing.probe import MediaProbe
from backend.editing.proc import MediaTools
from backend.editing.render import RenderInputs, RenderResult, render_short
from backend.editing.timeline import (
    LoudnessSpec,
    MusicSpec,
    SceneMotion,
    SceneSource,
    SceneTransition,
    Timeline,
    TimelineScene,
    input_sha256,
)
from backend.providers.base import AlignmentResult
from backend.workflows import calls
from backend.workflows.context import RunFacts, WorkflowContext
from backend.workflows.events import RunEventType, append_run_event
from backend.workflows.runs import get_run, lock_run_first

ALIGNMENT_SCHEMA_VERSION = 1
RENDER_FACTS_SCHEMA_VERSION = 1
_MEDIA_SUFFIX = {"image/png": ".png", "video/mp4": ".mp4", "audio/wav": ".wav"}


# -------------------------------------------------------------------------- alignment
def load_alignment(ctx: WorkflowContext, asset: Asset) -> AlignmentResult:
    raw = ctx.storage.get_bytes(
        calls.object_key(asset.uri or "", ctx.storage.bucket), max_bytes=8 * 1024 * 1024
    )
    data = json.loads(raw)
    if data.get("schema_version") != ALIGNMENT_SCHEMA_VERSION:
        raise ValidationFailedError("Unsupported alignment format.")
    return AlignmentResult.model_validate(
        {"words": data["words"], "duration_ms": data["duration_ms"], "usage": {}}
    )


# --------------------------------------------------------------------------- timeline
@dataclass(frozen=True, slots=True)
class RenderSources:
    storyboard_id: uuid.UUID
    scenes: tuple[tuple[Scene, Asset], ...]
    narration: Asset
    alignment: Asset


def load_render_sources(session: Session, run: WorkflowRun) -> RenderSources:
    """Everything the render needs, detached from the session."""
    board = session.get_one(Storyboard, run.current_storyboard_id)
    script = session.get_one(Script, board.script_id)
    if script.narration_asset_id is None or script.alignment_asset_id is None:
        raise ValidationFailedError("The narration or its word timings are missing.")
    rows = session.execute(
        select(Scene, Asset)
        .outerjoin(Asset, Asset.id == Scene.asset_id)
        .where(Scene.storyboard_id == board.id)
        .order_by(Scene.scene_index)
    ).all()
    incomplete = [s.scene_index for s, a in rows if a is None or a.status != "ready"]
    if not rows or incomplete:
        raise ValidationFailedError(
            "Some scenes have no ready visual.", details={"scenes": incomplete}
        )
    narration = session.get_one(Asset, script.narration_asset_id)
    alignment = session.get_one(Asset, script.alignment_asset_id)
    pairs = tuple((scene, asset) for scene, asset in rows if asset is not None)
    for obj in (narration, alignment, *(o for pair in pairs for o in pair)):
        session.expunge(obj)
    return RenderSources(board.id, pairs, narration, alignment)


def _enum[E: (SceneMotion, SceneTransition)](kind: type[E], value: str | None, default: E) -> E:
    try:
        return kind(value) if value else default
    except ValueError:
        return default


def build_timeline(
    settings: Settings, sources: RenderSources, alignment: AlignmentResult, *, seed: int
) -> Timeline:
    scenes = tuple(
        TimelineScene(
            index=scene.scene_index,
            scene_id=str(scene.id),
            start_ms=scene.start_ms,
            duration_ms=scene.duration_ms,
            source=SceneSource.CLIP if asset.kind == AssetKind.VIDEO.value else SceneSource.STILL,
            asset_id=str(asset.id),
            asset_sha256=asset.sha256 or "",
            motion=_enum(SceneMotion, scene.motion, SceneMotion.STATIC),
            transition_in=_enum(SceneTransition, scene.transition, SceneTransition.CUT),
        )
        for scene, asset in sources.scenes
    )
    duration = sum(s.duration_ms for s in scenes)
    return Timeline(
        duration_ms=duration,
        scenes=scenes,
        cues=tuple(captions.build_cues(alignment.words, total_ms=duration)),
        narration_sha256=sources.narration.sha256 or "",
        alignment_sha256=sources.alignment.sha256 or "",
        music=MusicSpec(seed=seed) if settings.render_music_enabled else None,
        loudness=LoudnessSpec(
            integrated_lufs=settings.render_loudness_lufs,
            tolerance_lu=settings.render_loudness_tolerance_lu,
            true_peak_max_dbtp=settings.render_true_peak_max_dbtp,
        ),
        x264_preset=settings.render_x264_preset,
        x264_crf=settings.render_x264_crf,
        mock_badge=any(
            asset.tier == ProviderTier.MOCK.value
            for asset in (sources.narration, *(a for _, a in sources.scenes))
        ),
    )


# ------------------------------------------------------------------------------ render
def render_done(session: Session, run: WorkflowRun) -> bool:
    if run.current_render_id is None:
        return False
    render = session.get(Render, run.current_render_id)
    return (
        render is not None
        and render.status == RenderStatus.READY.value
        and render.storyboard_id == run.current_storyboard_id
    )


def render_key(run_id: uuid.UUID, digest: str, kind: RenderKind) -> str:
    return f"render:{run_id}:{digest}:{kind.value}"


def _claim_renders(
    ctx: WorkflowContext, facts: RunFacts, storyboard_id: uuid.UUID, digest: str
) -> tuple[uuid.UUID, uuid.UUID, bool]:
    """(final id, preview id, already ready) for this exact set of inputs."""
    with ctx.sessions() as session, session.begin():
        run = lock_run_first(session, facts.run_id)
        ids: dict[RenderKind, Render] = {}
        for kind in (RenderKind.FINAL, RenderKind.PREVIEW):
            key = render_key(facts.run_id, digest, kind)
            row = session.scalar(select(Render).where(Render.idempotency_key == key))
            if row is None:
                row = Render(
                    run_id=facts.run_id, storyboard_id=storyboard_id, kind=kind.value,
                    status=RenderStatus.PENDING.value, idempotency_key=key, input_sha256=digest,
                )  # fmt: skip
                session.add(row)
                session.flush()
            ids[kind] = row
        final, preview = ids[RenderKind.FINAL], ids[RenderKind.PREVIEW]
        ready = final.status == RenderStatus.READY.value
        if ready:
            run.current_render_id = final.id
        return final.id, preview.id, ready


def _music_asset(ctx: WorkflowContext, facts: RunFacts, timeline: Timeline) -> Asset:
    """The procedural music bed for this timeline (created once, stored with its licence)."""
    spec = timeline.music
    if spec is None:  # pragma: no cover - callers check
        raise ValueError("this timeline has no music")
    key = f"music:{facts.run_id}:{spec.model}:{spec.seed}:{timeline.duration_ms}"
    with ctx.sessions() as session, session.begin():
        asset = session.scalar(select(Asset).where(Asset.idempotency_key == key).with_for_update())
        if asset is None:
            asset = Asset(
                channel_id=facts.channel_id, run_id=facts.run_id, kind=AssetKind.MUSIC.value,
                provider=audio.MUSIC_PROVIDER, tier=ProviderTier.LOCAL.value,
                model=audio.MUSIC_MODEL, status=AssetStatus.PENDING.value,
                idempotency_key=key, license=audio.MUSIC_LICENSE,
                disclosure={"synthetic": True, "procedural": True},
                provenance={"seed": spec.seed, "duration_ms": timeline.duration_ms},
            )  # fmt: skip
            session.add(asset)
            session.flush()
        if asset.status == AssetStatus.READY.value:
            session.expunge(asset)
            return asset
        asset_id = asset.id
    tools = MediaTools.from_settings(ctx.settings)
    with ctx.scratch() as workdir:
        path = audio.make_music_bed(
            tools, seed=spec.seed, duration_ms=timeline.duration_ms,
            destination=workdir / "music.wav",
        )  # fmt: skip
        storage_key = calls.storage_key(facts, asset_id, "audio/wav")
        stored = ctx.storage.put_file(storage_key, path, content_type="audio/wav")
    with ctx.sessions() as session, session.begin():
        row = session.get_one(Asset, asset_id, with_for_update=True)
        row.uri = f"s3://{ctx.storage.bucket}/{storage_key}"
        row.sha256, row.size_bytes = stored.sha256, stored.size_bytes
        row.mime_type, row.duration_ms = "audio/wav", timeline.duration_ms
        row.status = AssetStatus.READY.value
        session.flush()
        session.expunge(row)
        return row


def _finite(value: Any) -> Any:
    """JSONB has no Infinity/NaN: a silent measurement (-inf) is stored as null."""
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, Mapping):
        return {k: _finite(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_finite(v) for v in value]
    return value


def render_facts(result: RenderResult, digest: str, *, mock: bool) -> dict[str, Any]:
    facts: dict[str, Any] = {
        "schema_version": RENDER_FACTS_SCHEMA_VERSION,
        "input_sha256": digest,
        "final": result.final_probe.model_dump(),
        "preview": result.preview_probe.model_dump(),
        "loudness": result.loudness.model_dump(),
        "mix_loudness": result.mix_loudness.model_dump(),
        "corrective_gain_db": result.corrective_gain_db,
        "frames": [f.model_dump() for f in result.frames],
        "captions": {
            "cues": len(result.manifest["captions"]["boxes"]),
            "safe_zone_violations": list(result.safe_zone_violations),
        },
        "mock_inputs": mock,
    }
    return dict(_finite(facts))


def _render_object_key(facts: RunFacts, render_id: uuid.UUID, name: str) -> str:
    return f"channels/{facts.channel_id}/runs/{facts.run_id}/renders/{render_id}/{name}"


@dataclass(frozen=True, slots=True)
class _Uploaded:
    uri: str
    sha256: str
    size_bytes: int


def _upload(
    ctx: WorkflowContext, facts: RunFacts, render_id: uuid.UUID, path: Path, content_type: str
) -> _Uploaded:
    key = _render_object_key(facts, render_id, path.name)
    stored = ctx.storage.put_file(key, path, content_type=content_type)
    return _Uploaded(f"s3://{ctx.storage.bucket}/{key}", stored.sha256, stored.size_bytes)


@contextmanager
def _downloaded_inputs(
    ctx: WorkflowContext, sources: RenderSources, music: Asset | None
) -> Iterator[tuple[Path, dict[int, Path], Path, Path | None]]:
    with ctx.scratch() as workdir:
        files: dict[int, Path] = {}
        for scene, asset in sources.scenes:
            suffix = _MEDIA_SUFFIX.get(asset.mime_type or "", ".bin")
            files[scene.scene_index] = calls.download_asset(
                ctx, asset, workdir / f"scene_{scene.scene_index:03d}{suffix}"
            )
        narration = calls.download_asset(
            ctx, sources.narration,
            workdir / f"narration{_MEDIA_SUFFIX.get(sources.narration.mime_type or '', '.bin')}",
        )  # fmt: skip
        music_file = calls.download_asset(ctx, music, workdir / "music.wav") if music else None
        output = workdir / "render"
        output.mkdir()
        yield output, files, narration, music_file


def _dimensions(probe: MediaProbe) -> tuple[int | None, int | None]:
    return (probe.video.width, probe.video.height) if probe.video else (None, None)


def render_step(ctx: WorkflowContext, facts: RunFacts, attempt_id: uuid.UUID) -> None:
    with ctx.sessions() as session:
        sources = load_render_sources(session, get_run(session, facts.run_id))
    timeline = build_timeline(
        ctx.settings, sources, load_alignment(ctx, sources.alignment), seed=facts.seed
    )
    digest = input_sha256(timeline)
    final_id, preview_id, ready = _claim_renders(ctx, facts, sources.storyboard_id, digest)
    if ready:
        return
    music = _music_asset(ctx, facts, timeline) if timeline.music else None
    tools = MediaTools.from_settings(ctx.settings)
    with _downloaded_inputs(ctx, sources, music) as (workdir, files, narration, music_file):
        result = render_short(
            tools,
            RenderInputs(timeline=timeline, scene_files=files, narration=narration,
                         music=music_file),
            workdir,
        )  # fmt: skip
        manifest_path = workdir / "render_manifest.json"
        manifest_path.write_text(
            json.dumps(_finite(result.manifest), sort_keys=True, indent=1), encoding="utf-8"
        )
        final = _upload(ctx, facts, final_id, result.final, "video/mp4")
        preview = _upload(ctx, facts, preview_id, result.preview, "video/mp4")
        manifest = _upload(ctx, facts, final_id, manifest_path, "application/json")
        srt = _upload(ctx, facts, final_id, result.srt, "application/x-subrip")
        vtt = _upload(ctx, facts, final_id, result.vtt, "text/vtt")
        sheet = _upload(ctx, facts, final_id, result.contact_sheet, "image/png")
    facts_json = render_facts(result, digest, mock=timeline.mock_badge)
    with ctx.sessions() as session, session.begin():
        row = session.get_one(Render, final_id, with_for_update=True)
        row.uri, row.sha256, row.size_bytes = final.uri, final.sha256, final.size_bytes
        row.manifest_uri, row.captions_uri, row.captions_vtt_uri = manifest.uri, srt.uri, vtt.uri
        row.contact_sheet_uri = sheet.uri
        row.width, row.height = _dimensions(result.final_probe)
        row.duration_ms = round(result.final_probe.duration_s * 1000)
        row.probe = facts_json
        row.status = RenderStatus.READY.value
        small = session.get_one(Render, preview_id, with_for_update=True)
        small.uri, small.sha256, small.size_bytes = preview.uri, preview.sha256, preview.size_bytes
        small.manifest_uri = manifest.uri
        small.width, small.height = _dimensions(result.preview_probe)
        small.duration_ms = round(result.preview_probe.duration_s * 1000)
        small.probe = {"preview": facts_json["preview"]}
        small.status = RenderStatus.READY.value
        get_run(session, facts.run_id, for_update=True).current_render_id = final_id
        append_run_event(session, facts.run_id, RunEventType.RENDER_READY, {
            "render_id": str(final_id), "preview_id": str(preview_id),
            "sha256": final.sha256, "duration_ms": row.duration_ms,
        })  # fmt: skip


# ---------------------------------------------------------------------------- quality
def qa_done(session: Session, run: WorkflowRun) -> bool:
    """A report exists for the current render and did not fail (a failed one is redone)."""
    if run.current_render_id is None or run.current_metadata_id is None:
        return False
    render = session.get(Render, run.current_render_id)
    verdict = (render.qa_report or {}).get("verdict") if render else None
    return verdict in {"pass", "warn"}


def _metadata_is_current(session: Session, run: WorkflowRun, script_id: uuid.UUID) -> bool:
    if run.current_metadata_id is None:
        return False
    current = session.get_one(PublishMetadata, run.current_metadata_id)
    # The owner's own words are never overwritten; agent metadata follows the script.
    return current.author == ContentAuthor.OWNER.value or current.script_id == script_id


def next_metadata_revision(session: Session, run_id: uuid.UUID) -> int:
    last = session.scalar(
        select(func.max(PublishMetadata.revision)).where(PublishMetadata.run_id == run_id)
    )
    return (last or 0) + 1


def metadata_content(row: PublishMetadata) -> PublishMetadataContent:
    return PublishMetadataContent(
        title=row.title, description=row.description, tags=tuple(row.tags),
        language=row.language, contains_synthetic_media=row.contains_synthetic_media,
    )  # fmt: skip


def _run_sources(session: Session, script: Script) -> tuple[qa_seo.SourceRef, ...]:
    """Sources behind the claims the script uses, in first-use order."""
    rows = session.execute(
        select(Source.title, Source.url, ClaimSource.claim_id)
        .join(ClaimSource, ClaimSource.source_id == Source.id)
        .where(ClaimSource.claim_id.in_(script.claim_ids or []))
    ).all()
    order = {claim_id: i for i, claim_id in enumerate(script.claim_ids or [])}
    seen: dict[str, qa_seo.SourceRef] = {}
    for title, url, _ in sorted(rows, key=lambda r: order.get(r[2], 0)):
        seen.setdefault(url, qa_seo.SourceRef(title=title or url, url=url))
    return tuple(seen.values())


def write_agent_metadata(ctx: WorkflowContext, facts: RunFacts, tools: AgentTools) -> None:
    with ctx.sessions() as session:
        run = get_run(session, facts.run_id)
        board = session.get_one(Storyboard, run.current_storyboard_id)
        script = session.get_one(Script, board.script_id)
        if _metadata_is_current(session, run, script.id):
            return
        topic = session.scalar(select(Topic.title).where(Topic.run_id == facts.run_id))
        sources = _run_sources(session, script)
        script_id = script.id
        narration = full_narration(script.hook, script.body, script.payoff)
    content = qa_seo.write_metadata(
        tools,
        qa_seo.MetadataInput(
            topic=topic or facts.prompt, narration=narration, language=facts.language,
            niche=facts.niche, style=facts.style, sources=sources,
            prohibited_topics=facts.prohibited_topics, seed=facts.seed,
        ),
    )  # fmt: skip
    with ctx.sessions() as session, session.begin():
        run = get_run(session, facts.run_id, for_update=True)
        current = (
            session.get(PublishMetadata, run.current_metadata_id)
            if run.current_metadata_id
            else None
        )
        row = PublishMetadata(
            run_id=facts.run_id, revision=next_metadata_revision(session, facts.run_id),
            parent_revision=current.revision if current else None, script_id=script_id,
            title=content.title, description=content.description, tags=list(content.tags),
            language=content.language, contains_synthetic_media=content.contains_synthetic_media,
            author=ContentAuthor.AGENT.value, schema_version=content.schema_version,
            sha256=metadata_sha256(content, channel_id=facts.channel_id),
        )  # fmt: skip
        session.add(row)
        session.flush()
        run.current_metadata_id = row.id


def gather_qa_input(session: Session, settings: Settings, run: WorkflowRun) -> qa_seo.QAInput:
    """Collect every fact the review needs, for the current render and metadata."""
    render = session.get_one(Render, run.current_render_id)
    metadata = session.get_one(PublishMetadata, run.current_metadata_id)
    board = session.get_one(Storyboard, render.storyboard_id)
    script = session.get_one(Script, board.script_id)
    brief = session.get_one(Brief, run.brief_id)
    profile = session.scalar(
        select(ChannelProfile).where(ChannelProfile.channel_id == run.channel_id)
    )
    claim_rows = session.execute(
        select(Claim.id, Claim.status, func.count(ClaimSource.id))
        .outerjoin(ClaimSource, ClaimSource.claim_id == Claim.id)
        .where(Claim.id.in_(script.claim_ids or []))
        .group_by(Claim.id, Claim.status)
    ).all()
    known = {row[0] for row in claim_rows}
    claims = tuple(
        qa_seo.ClaimFact(str(cid), status == ClaimStatus.SUPPORTED.value, int(count))
        for cid, status, count in claim_rows
    ) + tuple(qa_seo.ClaimFact(str(cid), False, 0) for cid in script.claim_ids if cid not in known)
    other_scripts = session.execute(
        select(Script.id, Script.hook, Script.body, Script.payoff)
        .join(WorkflowRun, WorkflowRun.current_script_id == Script.id)
        .where(WorkflowRun.channel_id == run.channel_id, WorkflowRun.id != run.id)
        .order_by(Script.created_at.desc())
        .limit(200)
    ).all()
    other_titles = session.scalars(
        select(PublishMetadata.title)
        .join(WorkflowRun, WorkflowRun.current_metadata_id == PublishMetadata.id)
        .where(WorkflowRun.channel_id == run.channel_id, WorkflowRun.id != run.id)
        .limit(200)
    ).all()
    scene_assets = session.scalars(
        select(Asset).join(Scene, Scene.asset_id == Asset.id).where(Scene.storyboard_id == board.id)
    ).all()
    extra = session.scalars(
        select(Asset).where(
            Asset.run_id == run.id,
            Asset.kind.in_([AssetKind.NARRATION.value, AssetKind.MUSIC.value]),
            Asset.status == AssetStatus.READY.value,
        )
    ).all()
    assets = tuple(
        qa_seo.AssetFact(str(a.id), a.kind, a.tier, a.license, bool(a.disclosure.get("synthetic")))
        for a in {a.id: a for a in (*scene_assets, *extra)}.values()
    )
    return qa_seo.QAInput(
        render_sha256=render.sha256 or "",
        metadata_sha256=metadata.sha256,
        render_facts=render.probe,
        target_seconds=brief.target_seconds,
        loudness_target_lufs=settings.render_loudness_lufs,
        loudness_tolerance_lu=settings.render_loudness_tolerance_lu,
        true_peak_max_dbtp=settings.render_true_peak_max_dbtp,
        narration=full_narration(script.hook, script.body, script.payoff),
        script_claims=claims,
        other_scripts=tuple((str(sid), full_narration(h, b, p)) for sid, h, b, p in other_scripts),
        other_titles=tuple(other_titles),
        prohibited_topics=tuple(profile.prohibited_topics) if profile else (),
        metadata=metadata_content(metadata).model_dump(mode="json"),
        assets=assets,
    )


def store_review(session: Session, settings: Settings, run: WorkflowRun) -> qa_seo.QAReport:
    """Assess the current render and metadata and store the report on the render."""
    report = qa_seo.assess(gather_qa_input(session, settings, run))
    render = session.get_one(Render, run.current_render_id, with_for_update=True)
    render.qa_report = _finite(report.model_dump(mode="json"))
    append_run_event(session, run.id, RunEventType.QA_COMPLETED, {
        "render_id": str(render.id), "verdict": report.verdict.value,
        "failed": [c.id for c in report.failed],
        "warnings": [c.id for c in report.checks if c.status == "warn"],
    })  # fmt: skip
    return report


def qa_step(ctx: WorkflowContext, facts: RunFacts, attempt_id: uuid.UUID) -> None:
    write_agent_metadata(
        ctx, facts,
        AgentTools(llm=calls.make_llm_call(ctx, facts, attempt_id),
                   search=calls.make_search_call(ctx, facts, attempt_id)),
    )  # fmt: skip
    with ctx.sessions() as session, session.begin():
        store_review(session, ctx.settings, get_run(session, facts.run_id, for_update=True))
