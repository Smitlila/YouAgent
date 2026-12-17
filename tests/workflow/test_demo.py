"""`youagent demo`: the finished run's files are saved locally with a readable summary."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from sqlalchemy.orm import Session, sessionmaker

from backend.cli import _save_demo
from backend.core.settings import Settings
from backend.workflows.context import WorkflowContext
from tests.workflow.conftest import Channels, Runner


def test_demo_saves_the_render_and_its_review(
    *, ctx: WorkflowContext, runner: Runner, channels: Channels, settings: Settings,
    session_factory: sessionmaker[Session], tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    run_id = channels.brief(channels.create())[0]
    runner.run_inline(ctx, run_id)
    folder = _save_demo(session_factory, settings, run_id, tmp_path)
    assert folder == tmp_path / str(run_id)
    names = sorted(p.name for p in folder.iterdir())
    assert names == ["captions.srt", "captions.vtt", "contact-sheet.png", "final.mp4",
                     "manifest.json", "metadata.json", "preview.mp4", "qa-report.json"]  # fmt: skip
    assert (folder / "final.mp4").read_bytes()[4:8] == b"ftyp"
    assert (folder / "captions.vtt").read_text().startswith("WEBVTT")
    report = json.loads((folder / "qa-report.json").read_text())
    assert report["verdict"] in {"pass", "warn"}
    out = capsys.readouterr().out
    assert "h264 High yuv420p 1080x1920 30.0 fps" in out
    assert "MOCK test render" in out
    assert "Nothing was published" in out
