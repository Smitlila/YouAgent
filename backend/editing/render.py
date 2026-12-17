"""The FFmpeg editor: timeline in, playable Short and its companions out (D-011, D-042).

    scene segments (Ken Burns stills, normalised clips; each holds its last frame if the
    source is shorter than the scene) → transitions (crossfade, fade through black, cut)
    → burned-in caption track → narration + ducked music, loudness-normalised
    → final MP4 (H.264 High, yuv420p, 1080x1920, 30 fps, AAC 48 kHz)
    → measured loudness (one corrective gain pass if needed) → ffprobe
    → 540x960 preview, sampled frames + contact sheet, SRT/VTT, render manifest.

Pure file-in/file-out: no database, no object storage. Every command is an argument array
through `proc.run_tool`; only numbers and generated file names reach filter strings.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from functools import cache
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont, ImageStat
from pydantic import BaseModel, ConfigDict

from backend.editing import audio, captions
from backend.editing.probe import Loudness, MediaProbe, measure_loudness, probe_media
from backend.editing.proc import MediaTools, run_tool
from backend.editing.timeline import (
    SceneMotion,
    SceneSource,
    SceneTransition,
    Timeline,
    frame_at,
    input_sha256,
)

MANIFEST_SCHEMA_VERSION = 1
PREVIEW_WIDTH, PREVIEW_HEIGHT = 540, 960
MAX_SAMPLED_FRAMES = 12
SHEET_CELL = (270, 480)
_SHEET_LABEL = 36
_ZOOM = 0.10  # Ken Burns zoom travel (10 %)
_SEGMENT_CRF = "16"  # intermediates: visually lossless, re-encoded once in the final pass
_LOUDNORM_HEADROOM_DB = 1.0  # internal true-peak target below the ceiling (AAC overshoot)
_CORRECTION_MARGIN_DB = 0.3
_BLANK_STDDEV = 2.0


class FrameSample(BaseModel):
    model_config = ConfigDict(frozen=True)

    time_ms: int
    mean_luma: float
    stddev_luma: float
    blank: bool


@dataclass(frozen=True, slots=True)
class RenderInputs:
    timeline: Timeline
    scene_files: Mapping[int, Path]  # scene index → still image or video clip
    narration: Path
    music: Path | None


@dataclass(frozen=True, slots=True)
class RenderResult:
    final: Path
    preview: Path
    srt: Path
    vtt: Path
    contact_sheet: Path
    final_probe: MediaProbe
    preview_probe: MediaProbe
    loudness: Loudness
    mix_loudness: Loudness
    corrective_gain_db: float | None
    frames: tuple[FrameSample, ...]
    caption_boxes: tuple[captions.Box, ...]
    safe_zone_violations: tuple[str, ...]
    manifest: dict[str, Any]


@cache
def ffmpeg_version(tools: MediaTools) -> str:
    first_line = run_tool(tools, [tools.ffmpeg, "-version"], timeout_s=20).stdout.splitlines()
    return first_line[0].decode("utf-8", "replace")[:200] if first_line else "unknown"


def _encode_args(preset: str, crf: str) -> list[str]:
    return ["-c:v", "libx264", "-preset", preset, "-crf", crf, "-pix_fmt", "yuv420p"]


def _quiet(tools: MediaTools) -> list[str]:
    return [tools.ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y"]


# ----------------------------------------------------------------------------- segments
def _kenburns(motion: SceneMotion, frames: int) -> tuple[str, str, str]:
    """zoompan expressions (zoom, x, y) for a motion over `frames` output frames."""
    span = max(1, frames - 1)
    centre_x, centre_y = "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"
    match motion:
        case SceneMotion.ZOOM_IN:
            return f"1+{_ZOOM}*on/{span}", centre_x, centre_y
        case SceneMotion.ZOOM_OUT:
            return f"{1 + _ZOOM}-{_ZOOM}*on/{span}", centre_x, centre_y
        case SceneMotion.PAN_LEFT:
            return f"{1 + _ZOOM}", f"(iw-iw/zoom)*(1-on/{span})", centre_y
        case SceneMotion.PAN_RIGHT:
            return f"{1 + _ZOOM}", f"(iw-iw/zoom)*on/{span}", centre_y
        case _:
            return "1", "0", "0"


def _still_segment(
    tools: MediaTools, source: Path, destination: Path, *, motion: SceneMotion, frames: int,
    width: int, height: int, fps: int,
) -> None:  # fmt: skip
    # Upscale 2x once, then pan/zoom over it: sub-pixel steps, no visible jitter.
    zoom, x, y = _kenburns(motion, frames)
    big_w, big_h = width * 2, height * 2
    graph = (
        f"scale={big_w}:{big_h}:force_original_aspect_ratio=increase:flags=lanczos,"
        f"crop={big_w}:{big_h},"
        f"zoompan=z='{zoom}':x='{x}':y='{y}':d={frames}:s={width}x{height}:fps={fps},"
        "setsar=1,format=yuv420p"
    )
    run_tool(
        tools,
        [*_quiet(tools), "-i", str(source), "-vf", graph, "-frames:v", str(frames), "-an",
         *_encode_args("veryfast", _SEGMENT_CRF), str(destination)],
    )  # fmt: skip


def _clip_segment(
    tools: MediaTools, source: Path, destination: Path, *, frames: int, width: int, height: int,
    fps: int,
) -> None:  # fmt: skip
    # Fill the frame, resample to the timeline rate and hold the last frame when the clip
    # is shorter than the scene (provider clips are capped at 10 s).
    hold_s = frames / fps + 1
    graph = (
        f"scale={width}:{height}:force_original_aspect_ratio=increase:flags=lanczos,"
        f"crop={width}:{height},setsar=1,fps={fps},"
        f"tpad=stop_mode=clone:stop_duration={hold_s:.3f},format=yuv420p"
    )
    run_tool(
        tools,
        [*_quiet(tools), "-i", str(source), "-vf", graph, "-frames:v", str(frames), "-an",
         *_encode_args("veryfast", _SEGMENT_CRF), str(destination)],
    )  # fmt: skip


def _segments(
    tools: MediaTools, inputs: RenderInputs, workdir: Path
) -> tuple[list[Path], list[int], list[int]]:
    """Encode every scene; returns paths, scene start frames and overlap frames."""
    tl = inputs.timeline
    starts = [frame_at(scene.start_ms, tl.fps) for scene in tl.scenes]
    bounds = [*starts[1:], frame_at(tl.duration_ms, tl.fps)]
    overlaps = [frame_at(tl.overlap_ms(i), tl.fps) for i in range(len(tl.scenes))]
    paths: list[Path] = []
    for i, scene in enumerate(tl.scenes):
        frames = max(1, bounds[i] - starts[i] + overlaps[i])
        destination = workdir / f"segment_{i:03d}.mp4"
        source = inputs.scene_files[scene.index]
        if scene.source == SceneSource.STILL:
            _still_segment(tools, source, destination, motion=scene.motion, frames=frames,
                           width=tl.width, height=tl.height, fps=tl.fps)  # fmt: skip
        else:
            _clip_segment(tools, source, destination, frames=frames, width=tl.width,
                          height=tl.height, fps=tl.fps)  # fmt: skip
        paths.append(destination)
    return paths, starts, overlaps


def _video_graph(timeline: Timeline, starts: Sequence[int], overlaps: Sequence[int]) -> str:
    fps = timeline.fps
    # One timebase for every link: concat and xfade refuse to join mismatched timebases.
    parts = [f"[{i}:v]settb=AVTB,setpts=PTS-STARTPTS[s{i}]" for i in range(len(timeline.scenes))]
    current = "[s0]"
    for i in range(1, len(timeline.scenes)):
        label = f"[j{i}]"
        overlap = overlaps[i - 1]
        if overlap == 0:
            parts.append(f"{current}[s{i}]concat=n=2:v=1:a=0{label}")
        else:
            kind = (
                "fadeblack"
                if timeline.scenes[i].transition_in == SceneTransition.FADE_BLACK
                else "fade"
            )
            parts.append(
                f"{current}[s{i}]xfade=transition={kind}:duration={overlap / fps:.4f}"
                f":offset={starts[i] / fps:.4f}{label}"
            )
        current = label
    caption_input = len(timeline.scenes)
    parts.append(f"[{caption_input}:v]fps={fps},format=rgba[cap]")
    captioned = "[vout]" if not timeline.mock_badge else "[vcap]"
    parts.append(
        f"{current}[cap]overlay=x={captions.BAND.left}:y={captions.BAND.top}:format=auto"
        f":eof_action=pass,format=yuv420p{captioned}"
    )
    if timeline.mock_badge:
        badge_input = caption_input + 2  # after the caption track and the audio
        safe = captions.SAFE_ZONE
        parts.append(
            f"[vcap][{badge_input}:v]overlay=x={safe.left}:y={safe.top}"
            ":format=auto,format=yuv420p[vout]"
        )
    return ";".join(parts)


# -------------------------------------------------------------------------------- final
def _assemble(
    tools: MediaTools, inputs: RenderInputs, *, segments: Sequence[Path], cue_track: Path,
    audio_track: Path, destination: Path, graph: str, badge: Path | None,
) -> None:  # fmt: skip
    tl = inputs.timeline
    sources: list[str] = []
    for path in segments:
        sources += ["-i", str(path)]
    sources += ["-f", "concat", "-i", str(cue_track), "-i", str(audio_track)]
    if badge is not None:
        sources += ["-loop", "1", "-t", f"{tl.duration_ms / 1000:.3f}", "-i", str(badge)]
    audio_input = len(segments) + 1
    run_tool(
        tools,
        [*_quiet(tools), *sources, "-filter_complex", graph, "-map", "[vout]",
         "-map", f"{audio_input}:a", *_encode_args(tl.x264_preset, str(tl.x264_crf)),
         "-profile:v", "high", "-r", str(tl.fps), "-g", str(tl.fps * 2),
         "-c:a", "aac", "-b:a", "192k", "-ar", str(audio.SAMPLE_RATE), "-ac", "2",
         "-t", f"{tl.duration_ms / 1000:.3f}", "-movflags", "+faststart",
         "-map_metadata", "-1", "-fflags", "+bitexact", "-flags:v", "+bitexact",
         "-flags:a", "+bitexact", str(destination)],
    )  # fmt: skip


def _correct_gain(
    tools: MediaTools, video: Path, audio_track: Path, gain_db: float, destination: Path
) -> None:
    """Re-encode only the audio with a gain change; the video stream is copied."""
    run_tool(
        tools,
        [*_quiet(tools), "-i", str(video), "-i", str(audio_track), "-map", "0:v", "-map", "1:a",
         "-c:v", "copy", "-af", f"volume={gain_db:.2f}dB", "-c:a", "aac", "-b:a", "192k",
         "-ar", str(audio.SAMPLE_RATE), "-ac", "2", "-shortest", "-movflags", "+faststart",
         "-map_metadata", "-1", "-fflags", "+bitexact", "-flags:a", "+bitexact",
         str(destination)],
    )  # fmt: skip


def _needs_correction(loudness: Loudness, timeline: Timeline) -> float | None:
    spec = timeline.loudness
    off_target = abs(loudness.integrated_lufs - spec.integrated_lufs) > spec.tolerance_lu * 0.5
    too_hot = loudness.true_peak_dbtp > spec.true_peak_max_dbtp
    if not (off_target or too_hot):
        return None
    gain = spec.integrated_lufs - loudness.integrated_lufs
    ceiling = spec.true_peak_max_dbtp - _CORRECTION_MARGIN_DB
    return min(gain, ceiling - loudness.true_peak_dbtp)


def _preview(tools: MediaTools, final: Path, destination: Path) -> None:
    run_tool(
        tools,
        [*_quiet(tools), "-i", str(final),
         "-vf", f"scale={PREVIEW_WIDTH}:{PREVIEW_HEIGHT}:flags=lanczos,setsar=1",
         *_encode_args("veryfast", "28"), "-profile:v", "high", "-c:a", "aac", "-b:a", "96k",
         "-ar", str(audio.SAMPLE_RATE), "-movflags", "+faststart", "-map_metadata", "-1",
         "-fflags", "+bitexact", str(destination)],
    )  # fmt: skip


# ------------------------------------------------------------------- frames and sheet
def _sample_times(timeline: Timeline) -> list[int]:
    mids = [scene.start_ms + scene.duration_ms // 2 for scene in timeline.scenes]
    if len(mids) <= MAX_SAMPLED_FRAMES:
        return mids
    step = len(mids) / MAX_SAMPLED_FRAMES
    return [mids[int(i * step)] for i in range(MAX_SAMPLED_FRAMES)]


def _sample_frames(
    tools: MediaTools, final: Path, timeline: Timeline, workdir: Path
) -> list[tuple[FrameSample, Path]]:
    samples: list[tuple[FrameSample, Path]] = []
    for i, time_ms in enumerate(_sample_times(timeline)):
        path = workdir / f"frame_{i:02d}.png"
        run_tool(
            tools,
            [*_quiet(tools), "-ss", f"{time_ms / 1000:.3f}", "-i", str(final), "-frames:v", "1",
             "-vf", f"scale={SHEET_CELL[0]}:{SHEET_CELL[1]}:flags=bicubic", str(path)],
            timeout_s=60,
        )  # fmt: skip
        with Image.open(path) as image:
            stat = ImageStat.Stat(image.convert("L"))
        mean, stddev = float(stat.mean[0]), float(stat.stddev[0])
        sample = FrameSample(
            time_ms=time_ms, mean_luma=round(mean, 2), stddev_luma=round(stddev, 2),
            blank=stddev < _BLANK_STDDEV,
        )  # fmt: skip
        samples.append((sample, path))
    return samples


def _contact_sheet(samples: Sequence[tuple[FrameSample, Path]], destination: Path) -> None:
    cols = min(4, max(1, len(samples)))
    rows = math.ceil(len(samples) / cols)
    cell_w, cell_h = SHEET_CELL
    sheet = Image.new("RGB", (cols * cell_w, rows * (cell_h + _SHEET_LABEL)), (18, 18, 18))
    draw = ImageDraw.Draw(sheet)
    font = ImageFont.load_default(size=20)
    for i, (sample, path) in enumerate(samples):
        x, y = (i % cols) * cell_w, (i // cols) * (cell_h + _SHEET_LABEL)
        with Image.open(path) as frame:
            sheet.paste(frame.convert("RGB"), (x, y))
        seconds = sample.time_ms / 1000
        label = f"#{i + 1}  {int(seconds // 60)}:{seconds % 60:04.1f}"
        draw.text((x + 10, y + cell_h + 7), label, font=font, fill=(230, 230, 230))
    sheet.save(destination, format="PNG", compress_level=6)


# ------------------------------------------------------------------------------- main
def render_short(tools: MediaTools, inputs: RenderInputs, workdir: Path) -> RenderResult:
    """Render the final Short and its companions into `workdir`."""
    tl = inputs.timeline
    missing = [s.index for s in tl.scenes if s.index not in inputs.scene_files]
    if missing:
        raise ValueError(f"scene files missing for scenes {missing}")
    segments, starts, overlaps = _segments(tools, inputs, workdir)
    cue_track = captions.write_cue_track(tl.cues, workdir / "captions", total_ms=tl.duration_ms)

    mix = audio.mix_voice_and_music(
        tools, narration=inputs.narration, music=inputs.music, duration_ms=tl.duration_ms,
        destination=workdir / "mix.wav",
    )  # fmt: skip
    normalized = audio.normalize_loudness(
        tools, mix, workdir / "normalized.wav", target_lufs=tl.loudness.integrated_lufs,
        true_peak_dbtp=tl.loudness.true_peak_max_dbtp - _LOUDNORM_HEADROOM_DB,
    )  # fmt: skip

    badge = None
    if tl.mock_badge:
        badge = workdir / "mock_badge.png"
        captions.render_mock_badge(badge)
    final = workdir / "final.mp4"
    _assemble(
        tools, inputs, segments=segments, cue_track=cue_track.concat_file,
        audio_track=normalized.path, destination=final, graph=_video_graph(tl, starts, overlaps),
        badge=badge,
    )  # fmt: skip
    loudness = measure_loudness(
        tools, final, target_lufs=tl.loudness.integrated_lufs,
        true_peak_dbtp=tl.loudness.true_peak_max_dbtp,
    )  # fmt: skip
    gain = _needs_correction(loudness, tl)
    if gain is not None:
        corrected = workdir / "final_corrected.mp4"
        _correct_gain(tools, final, normalized.path, gain, corrected)
        corrected.replace(final)
        loudness = measure_loudness(
            tools, final, target_lufs=tl.loudness.integrated_lufs,
            true_peak_dbtp=tl.loudness.true_peak_max_dbtp,
        )  # fmt: skip

    final_probe = probe_media(tools, final)
    preview = workdir / "preview.mp4"
    _preview(tools, final, preview)
    preview_probe = probe_media(tools, preview)
    samples = _sample_frames(tools, final, tl, workdir)
    sheet = workdir / "contact_sheet.png"
    _contact_sheet(samples, sheet)
    srt, vtt = workdir / "captions.srt", workdir / "captions.vtt"
    srt.write_text(captions.to_srt(tl.cues), encoding="utf-8")
    vtt.write_text(captions.to_vtt(tl.cues), encoding="utf-8")
    violations = captions.safe_zone_violations(cue_track.boxes)

    manifest: dict[str, Any] = {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "input_sha256": input_sha256(tl),
        "timeline": tl.model_dump(mode="json"),
        "tools": {"ffmpeg": ffmpeg_version(tools), "caption_font": captions.FONT_NAME},
        "encoding": {
            "video": {
                "codec": "libx264",
                "profile": "high",
                "preset": tl.x264_preset,
                "crf": tl.x264_crf,
                "pix_fmt": "yuv420p",
                "fps": tl.fps,
                "gop": tl.fps * 2,
            },
            "audio": {
                "codec": "aac",
                "bitrate": "192k",
                "sample_rate": audio.SAMPLE_RATE,
                "channels": 2,
            },
            "preview": {"width": PREVIEW_WIDTH, "height": PREVIEW_HEIGHT, "crf": 28},
        },
        "audio": {
            "music": None
            if inputs.music is None
            else {
                "provider": audio.MUSIC_PROVIDER,
                "model": audio.MUSIC_MODEL,
                "license": audio.MUSIC_LICENSE,
                "gain": audio.MUSIC_GAIN,
            },
            "mix_loudness": normalized.measured.model_dump(),
            "loudnorm_true_peak_target_dbtp": tl.loudness.true_peak_max_dbtp
            - _LOUDNORM_HEADROOM_DB,
            "corrective_gain_db": None if gain is None else round(gain, 2),
        },
        "captions": {
            "cues": len(tl.cues),
            "safe_zone": asdict(captions.SAFE_ZONE),
            "band": asdict(captions.BAND),
            "boxes": [asdict(box) for box in cue_track.boxes],
        },
        "mock_badge": tl.mock_badge,
    }
    return RenderResult(
        final=final, preview=preview, srt=srt, vtt=vtt, contact_sheet=sheet,
        final_probe=final_probe, preview_probe=preview_probe, loudness=loudness,
        mix_loudness=normalized.measured, corrective_gain_db=gain,
        frames=tuple(s for s, _ in samples), caption_boxes=cue_track.boxes,
        safe_zone_violations=tuple(violations), manifest=manifest,
    )  # fmt: skip
