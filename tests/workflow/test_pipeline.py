"""M2a + M2b acceptance: a brief with `count: 2` → 2 runs → each is rendered, reviewed and
waits for publish approval with a valid MP4.

Real PostgreSQL, Redis, Garage and FFmpeg; mock providers; both queues played in-process.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from itertools import pairwise

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.core.errors import NotFoundError
from backend.db.models import (
    Asset,
    Claim,
    ClaimSource,
    PublishMetadata,
    Render,
    Scene,
    Script,
    Source,
    StepAttempt,
    Storyboard,
    Topic,
    WorkflowRun,
)
from backend.domain.enums import (
    AssetKind,
    AssetStatus,
    ClaimStatus,
    RunStatus,
    StepStatus,
    WorkflowStep,
)
from backend.providers.storage.s3 import S3Storage
from backend.workflows.context import WorkflowContext
from backend.workflows.events import list_run_events
from backend.workflows.executor import Outcome
from backend.workflows.graph import Queue
from tests.workflow.conftest import Channels, ContextFactory, Runner, load_config

EXPECTED_STEPS = {
    WorkflowStep.RESEARCH.value,
    WorkflowStep.SCRIPT.value,
    WorkflowStep.STORYBOARD.value,
    WorkflowStep.SPEND_GATE.value,
    WorkflowStep.NARRATE.value,
    WorkflowStep.RETIME.value,
    WorkflowStep.VISUALS.value,
    WorkflowStep.RENDER.value,
    WorkflowStep.QA.value,
}
PIPELINE = [Outcome.HANDOVER, Outcome.HANDOVER, Outcome.FINISHED]  # default → media → default


def _object(storage: S3Storage, uri: str) -> bytes:
    return storage.get_bytes(uri.removeprefix(f"s3://{storage.bucket}/"))


def test_count_two_brief_runs_both_render_and_wait_for_publish_approval(
    ctx: WorkflowContext, runner: Runner, channels: Channels, db: Session, storage: S3Storage
) -> None:
    channel = channels.create()
    run_ids = channels.brief(channel, count=2)
    assert len(run_ids) == 2

    for run_id in run_ids:
        results = runner.run_inline(ctx, run_id)
        assert [r.outcome for r in results] == PIPELINE
        assert [r.next_queue for r in results[:2]] == [Queue.MEDIA, Queue.DEFAULT]

    titles = set()
    for run_id in run_ids:
        db.expire_all()
        run = db.get_one(WorkflowRun, run_id)
        assert run.status == RunStatus.AWAITING_PUBLISH_APPROVAL.value
        assert run.error_code is None
        assert run.spend_estimate_micro_usd == 0
        attempts = db.scalars(select(StepAttempt).where(StepAttempt.run_id == run_id)).all()
        assert {a.step for a in attempts} == EXPECTED_STEPS  # native timestamps: no align call
        assert all(a.status == StepStatus.SUCCEEDED.value for a in attempts)
        assert all(a.attempt == 1 for a in attempts)

        titles.add(_check_research(db, run))
        scenes, narration = _check_script_and_storyboard(db, run)
        _check_assets(db, storage, run, scenes, narration)
        _check_render(db, storage, run)
        events = [e.type for e in list_run_events(db, run_id, limit=500)]
        assert events[0] == "run.created"
        assert {"asset.ready", "render.ready", "qa.completed"} <= set(events)

    assert len(titles) == 2, "the two runs of one brief must cover different topics"


def _check_research(db: Session, run: WorkflowRun) -> str:
    """Topic, sources and evidence-backed claims; returns the topic title."""
    topic = db.scalars(select(Topic).where(Topic.run_id == run.id)).one()
    assert db.scalar(select(func.count()).select_from(Source).where(Source.run_id == run.id))
    claims = db.scalars(select(Claim).where(Claim.run_id == run.id)).all()
    supported = [c for c in claims if c.status == ClaimStatus.SUPPORTED.value]
    assert len(supported) >= 2
    assert db.scalar(
        select(func.count()).select_from(ClaimSource)
        .where(ClaimSource.claim_id.in_([c.id for c in claims]))
    ) == len(claims)  # fmt: skip
    script = db.get_one(Script, run.current_script_id)
    assert set(script.claim_ids) <= {c.id for c in supported}
    return topic.title


def _check_script_and_storyboard(db: Session, run: WorkflowRun) -> tuple[list[Scene], Asset]:
    script = db.get_one(Script, run.current_script_id)
    assert script.revision == 1
    assert script.narration_asset_id is not None
    assert script.alignment_asset_id is not None
    board = db.get_one(Storyboard, run.current_storyboard_id)
    scenes = list(db.scalars(
        select(Scene).where(Scene.storyboard_id == board.id).order_by(Scene.scene_index)
    ))  # fmt: skip
    assert len(scenes) >= 2
    # Re-timed from the real narration: contiguous, and summing to the audio length.
    narration = db.get_one(Asset, script.narration_asset_id)
    assert scenes[0].start_ms == 0
    for before, after in pairwise(scenes):
        assert after.start_ms == before.start_ms + before.duration_ms
    assert board.total_duration_ms == narration.duration_ms
    assert sum(s.duration_ms for s in scenes) == narration.duration_ms
    assert 30_000 <= (narration.duration_ms or 0) <= 60_000
    return scenes, narration


def _check_assets(
    db: Session, storage: S3Storage, run: WorkflowRun, scenes: list[Scene], narration: Asset
) -> None:
    every = db.scalars(select(Asset).where(Asset.run_id == run.id)).all()
    assert all(a.status == AssetStatus.READY.value for a in every)
    music = [a for a in every if a.kind == AssetKind.MUSIC.value]
    assert [(a.provider, a.tier, a.cost_micro_usd) for a in music] == [
        ("youagent-procedural-music", "local", 0)
    ]
    assets = [a for a in every if a.kind != AssetKind.MUSIC.value]
    assert all(a.provider.startswith("mock-") and a.tier == "mock" for a in assets)
    assert all(a.cost_micro_usd == 0 for a in assets)
    kinds = [a.kind for a in assets]
    assert kinds.count(AssetKind.NARRATION.value) == 1
    assert kinds.count(AssetKind.ALIGNMENT.value) == 1
    assert kinds.count(AssetKind.IMAGE.value) == len(scenes)
    clips = [s for s in scenes if s.asset_type == "generated_video"]
    assert kinds.count(AssetKind.VIDEO.value) == len(clips) >= 1
    for scene in scenes:
        expected = "video" if scene.asset_type == "generated_video" else "image"
        assert db.get_one(Asset, scene.asset_id).kind == expected
    # Every asset is really in Garage, and its stored hash matches the bytes.
    for asset in assets:
        assert asset.uri
        assert asset.sha256
        data = _object(storage, asset.uri)
        assert hashlib.sha256(data).hexdigest() == asset.sha256
        assert len(data) == asset.size_bytes
    audio = _object(storage, narration.uri or "")
    assert audio[:4] == b"RIFF"
    assert audio[8:12] == b"WAVE"
    clip_asset = db.get_one(Asset, clips[0].asset_id)
    assert _object(storage, clip_asset.uri or "")[4:8] == b"ftyp"


def _check_render(db: Session, storage: S3Storage, run: WorkflowRun) -> None:
    """The final render is a valid Short, its hash matches, and QA passed or warned."""
    render = db.get_one(Render, run.current_render_id)
    assert (render.kind, render.status) == ("final", "ready")
    assert render.storyboard_id == run.current_storyboard_id
    data = _object(storage, render.uri or "")
    assert hashlib.sha256(data).hexdigest() == render.sha256
    assert len(data) == render.size_bytes
    assert (render.width, render.height) == (1080, 1920)
    assert 30_000 <= (render.duration_ms or 0) <= 60_000
    video = render.probe["final"]["video"]
    audio = render.probe["final"]["audio"]
    assert (video["codec_name"], video["profile"], video["pix_fmt"]) == ("h264", "High", "yuv420p")
    assert video["frame_rate"] == 30
    assert (audio["codec_name"], audio["sample_rate"]) == ("aac", 48000)
    assert render.probe["captions"]["safe_zone_violations"] == []
    loudness = render.probe["loudness"]
    assert abs(loudness["integrated_lufs"] + 14) <= 1.0
    assert loudness["true_peak_dbtp"] <= -1.0
    report = render.qa_report
    assert report["verdict"] in {"pass", "warn"}
    assert "not a guarantee" in report["disclaimer"]
    metadata = db.get_one(PublishMetadata, run.current_metadata_id)
    assert report["metadata_sha256"] == metadata.sha256
    assert report["render_sha256"] == render.sha256
    assert metadata.contains_synthetic_media is True
    previews = db.scalars(
        select(Render).where(Render.run_id == run.id, Render.kind == "preview")
    ).all()
    assert [p.status for p in previews] == ["ready"]
    for uri in (render.manifest_uri, render.captions_uri, render.captions_vtt_uri,
                render.contact_sheet_uri):  # fmt: skip
        assert uri
        assert _object(storage, uri)


def test_rerunning_a_finished_run_changes_nothing(
    ctx: WorkflowContext, runner: Runner, channels: Channels, db: Session
) -> None:
    run_id = channels.brief(channels.create())[0]
    runner.run_inline(ctx, run_id)
    before = db.scalar(select(func.count()).select_from(Asset).where(Asset.run_id == run_id))

    again = runner.advance(ctx, run_id, Queue.DEFAULT)
    assert again.outcome == Outcome.IDLE  # waiting for the owner is not processing
    after = db.scalar(select(func.count()).select_from(Asset).where(Asset.run_id == run_id))
    assert before == after


def test_unknown_run_id_is_rejected(ctx: WorkflowContext, runner: Runner) -> None:
    with pytest.raises(NotFoundError):
        runner.advance(ctx, uuid.uuid4())


def test_tts_without_word_timings_goes_through_the_aligner(
    make_context: ContextFactory,
    runner: Runner,
    channels: Channels,
    db: Session,
    storage: S3Storage,
) -> None:
    ctx = make_context(load_config(mock_tts={"options": {"native_word_timestamps": False}}))
    run_id = channels.brief(channels.create())[0]
    runner.run_inline(ctx, run_id)

    db.expire_all()
    run = db.get_one(WorkflowRun, run_id)
    assert run.status == RunStatus.AWAITING_PUBLISH_APPROVAL.value
    steps = {a.step for a in db.scalars(select(StepAttempt).where(StepAttempt.run_id == run_id))}
    assert steps == EXPECTED_STEPS | {WorkflowStep.ALIGN.value}
    script = db.get_one(Script, run.current_script_id)
    alignment = db.get_one(Asset, script.alignment_asset_id)
    assert (alignment.provider, alignment.kind) == ("mock-transcription", "alignment")
    payload = json.loads(_object(storage, alignment.uri or ""))
    assert payload["source"] == "aligner"
    narration = db.get_one(Asset, script.narration_asset_id)
    assert payload["duration_ms"] == narration.duration_ms
    _check_script_and_storyboard(db, run)  # re-timed from the aligner's words
