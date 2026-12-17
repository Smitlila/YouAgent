"""M2b units: captions (cues, SRT/VTT, drawing, safe zone), timeline hashing, probe parsing."""

from __future__ import annotations

import json
from itertools import pairwise
from pathlib import Path

import pytest
from PIL import Image

from backend.editing.audio import music_expression
from backend.editing.captions import (
    BAND,
    SAFE_ZONE,
    Box,
    CaptionCue,
    build_cues,
    render_cue,
    render_mock_badge,
    safe_zone_violations,
    to_srt,
    to_vtt,
    write_cue_track,
)
from backend.editing.probe import _loudness, _rate, parse_loudnorm, parse_probe
from backend.editing.proc import MediaToolError
from backend.editing.timeline import (
    LoudnessSpec,
    MusicSpec,
    SceneMotion,
    SceneSource,
    SceneTransition,
    Timeline,
    TimelineScene,
    frame_at,
    input_sha256,
)
from backend.providers.base import WordTiming


def words(*items: tuple[str, int, int]) -> list[WordTiming]:
    return [WordTiming(text=t, start_ms=s, end_ms=e) for t, s, e in items]


# ---------------------------------------------------------------------------- captions
def test_cues_are_short_ordered_and_break_after_punctuation() -> None:
    spoken = words(("Octopuses", 0, 400), ("have", 420, 600), ("three", 620, 900),
                   ("hearts.", 920, 1300), ("Blue", 1500, 1700), ("blood", 1720, 2000),
                   ("flows", 2400, 2600), ("\x07", 2600, 2610))  # fmt: skip
    cues = build_cues(spoken, total_ms=3000)
    assert [c.text for c in cues] == ["Octopuses have three", "hearts.", "Blue blood flows"]
    assert all(len(c.text.split()) <= 3 and len(c.text) <= 24 for c in cues)
    for before, after in pairwise(cues):
        assert before.end_ms <= after.start_ms
    assert cues[0].end_ms == cues[1].start_ms  # a 20 ms gap is bridged
    assert cues[1].end_ms == cues[2].start_ms == 1500  # a 200 ms gap (< 250 ms) is bridged
    assert [c.index for c in cues] == [0, 1, 2]
    assert cues[-1].end_ms <= 3000


def test_long_words_and_long_pauses_split_cues() -> None:
    cues = build_cues(words(("Supercalifragilistic", 0, 500), ("expialidocious", 500, 900),
                            ("then", 900, 1000), ("later", 5000, 5200)), total_ms=6000)  # fmt: skip
    assert [c.text for c in cues] == ["Supercalifragilistic", "expialidocious then", "later"]
    assert cues[-1].end_ms - cues[-1].start_ms >= 300  # minimum readable duration


def test_srt_and_vtt_are_well_formed_and_escaped() -> None:
    cues = [CaptionCue(index=0, start_ms=0, end_ms=1500, text="A --> B"),
            CaptionCue(index=1, start_ms=61_000, end_ms=3_661_001, text="x < y & z")]  # fmt: skip
    srt = to_srt(cues)
    assert srt.startswith("1\n00:00:00,000 --> 00:00:01,500\nA -> B\n")
    assert "2\n00:01:01,000 --> 01:01:01,001\nx < y & z\n" in srt
    vtt = to_vtt(cues)
    assert vtt.startswith("WEBVTT\n\n00:00:00.000 --> 00:00:01.500\nA -> B\n")
    assert "x &lt; y &amp; z" in vtt


def test_cue_images_stay_inside_the_safe_zone(tmp_path: Path) -> None:
    for text in ("Hi", "A fairly long caption line that must wrap", "W" * 60, "WWW " * 30):
        box = render_cue(text, tmp_path / "cue.png")
        assert box.inside(BAND)
        assert box.inside(SAFE_ZONE)
        with Image.open(tmp_path / "cue.png") as image:
            assert image.mode == "RGBA"
            assert image.size == (BAND.right - BAND.left, BAND.bottom - BAND.top)
    badge = render_mock_badge(tmp_path / "badge.png")
    assert badge.inside(SAFE_ZONE)
    assert safe_zone_violations([badge]) == []
    outside = Box(0, 0, 100, 100)
    assert safe_zone_violations([outside]) == ["cue 0: box (0,0)-(100,100) leaves the safe zone"]


def test_cue_track_lists_every_cue_and_gap_with_generated_names(tmp_path: Path) -> None:
    cues = [CaptionCue(index=0, start_ms=500, end_ms=1500, text="One"),
            CaptionCue(index=1, start_ms=1500, end_ms=2000, text="../../etc/passwd")]  # fmt: skip
    track = write_cue_track(cues, tmp_path / "cues", total_ms=3000)
    lines = track.concat_file.read_text().splitlines()
    assert lines == [
        "ffconcat version 1.0",
        "file blank.png", "duration 0.500",
        "file cue_0000.png", "duration 1.000",
        "file cue_0001.png", "duration 0.500",
        "file blank.png", "duration 1.000",
        "file blank.png",
    ]  # fmt: skip
    assert len(track.boxes) == 2
    assert sorted(p.name for p in (tmp_path / "cues").iterdir()) == [
        "blank.png", "captions.ffconcat", "cue_0000.png", "cue_0001.png",
    ]  # fmt: skip


# ---------------------------------------------------------------------------- timeline
def timeline(**overrides: object) -> Timeline:
    scenes = tuple(
        TimelineScene(index=i, scene_id=f"s{i}", start_ms=i * 3000, duration_ms=3000,
                      source=SceneSource.STILL, asset_id=f"a{i}", asset_sha256="0" * 64,
                      motion=SceneMotion.ZOOM_IN,
                      transition_in=[SceneTransition.CUT, SceneTransition.CROSSFADE,
                                     SceneTransition.FADE_BLACK][i])
        for i in range(3)
    )  # fmt: skip
    values: dict[str, object] = {
        "duration_ms": 9000, "scenes": scenes, "cues": (), "narration_sha256": "n" * 64,
        "alignment_sha256": "a" * 64, "music": MusicSpec(seed=1),
        "loudness": LoudnessSpec(integrated_lufs=-14, tolerance_lu=1, true_peak_max_dbtp=-1),
        "x264_preset": "medium", "x264_crf": 20,
    }  # fmt: skip
    return Timeline.model_validate(values | overrides)


def test_transition_overlaps_follow_the_next_scene() -> None:
    line = timeline()
    assert [line.overlap_ms(i) for i in range(3)] == [400, 400, 0]
    short = line.model_copy(update={"scenes": (
        line.scenes[0].model_copy(update={"duration_ms": 600}), *line.scenes[1:])})  # fmt: skip
    assert short.overlap_ms(0) == 200  # at most a third of either scene


def test_the_input_hash_covers_every_render_input() -> None:
    base = input_sha256(timeline())
    assert base == input_sha256(timeline())
    assert base != input_sha256(timeline(music=MusicSpec(seed=2)))
    assert base != input_sha256(timeline(x264_crf=21))
    assert base != input_sha256(timeline(mock_badge=True))
    assert base != input_sha256(timeline(narration_sha256="m" * 64))
    assert frame_at(1000) == 30
    assert frame_at(33) == 1


def test_music_is_a_pure_function_of_the_seed() -> None:
    assert music_expression(3) == music_expression(3)
    assert music_expression(3) != music_expression(4)
    assert music_expression(3, detune_hz=0.7) != music_expression(3)
    assert "," in music_expression(3)  # quoted when used in a filter graph


# ------------------------------------------------------------------------------- probe
PROBE = {
    "streams": [
        {"codec_type": "video", "codec_name": "h264", "profile": "High", "pix_fmt": "yuv420p",
         "width": 1080, "height": 1920, "avg_frame_rate": "30/1", "duration": "41.0"},
        {"codec_type": "audio", "codec_name": "aac", "sample_rate": "48000", "channels": 2,
         "avg_frame_rate": "0/0", "duration": "41.02"},
    ],
    "format": {"format_name": "mov,mp4", "duration": "41.02", "size": "123456",
               "bit_rate": "24000"},
}  # fmt: skip


def test_probe_output_is_parsed() -> None:
    probe = parse_probe(json.dumps(PROBE).encode())
    assert probe.video is not None
    assert probe.audio is not None
    assert (probe.video.frame_rate, probe.video.width) == (30.0, 1080)
    assert (probe.audio.sample_rate, probe.audio.frame_rate) == (48000, None)
    assert (probe.size_bytes, probe.bit_rate) == (123456, 24000)
    with pytest.raises(MediaToolError):
        parse_probe(b"not json")
    with pytest.raises(MediaToolError):
        parse_probe(json.dumps({"streams": []}).encode())
    assert _rate("N/A") is None
    assert _rate("1/0") is None
    assert _rate("30000/1001") == pytest.approx(29.97, abs=0.01)


def test_loudnorm_measurement_is_parsed() -> None:
    tail = (
        '[Parsed_loudnorm_0] \n{\n "input_i" : "-14.02", "input_tp" : "-2.10",\n'
        ' "input_lra" : "3.40", "input_thresh" : "-24.3", "target_offset" : "0.02"\n}\n'
    )
    values = parse_loudnorm(tail)
    measured = _loudness(values)
    assert (measured.integrated_lufs, measured.true_peak_dbtp) == (-14.02, -2.1)
    silent = _loudness(values | {"input_i": "-inf"})
    assert silent.integrated_lufs == float("-inf")
    for bad in ("no json here", "{not json}", "[1, 2]"):
        with pytest.raises(MediaToolError):
            parse_loudnorm(bad)
    with pytest.raises(MediaToolError):
        _loudness({"input_i": "-14"})
