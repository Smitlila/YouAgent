"""ffprobe and loudness measurement of media files (spec §06: validate with ffprobe).

Both run through the subprocess gateway (`proc.run_tool`). Output is parsed into typed
models; anything unexpected raises `MediaToolError`, never a silent default.
"""

from __future__ import annotations

import json
from fractions import Fraction
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, ValidationError

from backend.editing.proc import MediaToolError, MediaTools, run_tool

_PROBE_TIMEOUT_S = 60.0


class StreamInfo(BaseModel):
    model_config = ConfigDict(frozen=True)

    codec_type: str
    codec_name: str | None = None
    profile: str | None = None
    pix_fmt: str | None = None
    width: int | None = None
    height: int | None = None
    frame_rate: float | None = None
    sample_rate: int | None = None
    channels: int | None = None
    duration_s: float | None = None


class MediaProbe(BaseModel):
    model_config = ConfigDict(frozen=True)

    format_name: str
    duration_s: float
    size_bytes: int
    bit_rate: int | None
    video: StreamInfo | None
    audio: StreamInfo | None


class Loudness(BaseModel):
    """EBU R128 measurement of a file's audio (as reported by FFmpeg's loudnorm)."""

    model_config = ConfigDict(frozen=True)

    integrated_lufs: float
    true_peak_dbtp: float
    lra_lu: float
    threshold_lufs: float
    target_offset_lu: float


def _rate(value: str | None) -> float | None:
    if not value or value in {"0/0", "N/A"}:
        return None
    try:
        return float(Fraction(value))
    except (ValueError, ZeroDivisionError):
        return None


def _float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _stream(raw: dict[str, Any]) -> StreamInfo:
    sample_rate = raw.get("sample_rate")
    return StreamInfo(
        codec_type=str(raw.get("codec_type")),
        codec_name=raw.get("codec_name"),
        profile=raw.get("profile"),
        pix_fmt=raw.get("pix_fmt"),
        width=raw.get("width"),
        height=raw.get("height"),
        frame_rate=_rate(raw.get("avg_frame_rate")) or _rate(raw.get("r_frame_rate")),
        sample_rate=int(sample_rate) if sample_rate else None,
        channels=raw.get("channels"),
        duration_s=_float(raw.get("duration")),
    )


def parse_probe(stdout: bytes) -> MediaProbe:
    try:
        data = json.loads(stdout)
        streams = [_stream(s) for s in data.get("streams", [])]
        fmt = data["format"]
        bit_rate = _float(fmt.get("bit_rate"))
        return MediaProbe(
            format_name=str(fmt["format_name"]),
            duration_s=float(fmt["duration"]),
            size_bytes=int(fmt["size"]),
            bit_rate=int(bit_rate) if bit_rate is not None else None,
            video=next((s for s in streams if s.codec_type == "video"), None),
            audio=next((s for s in streams if s.codec_type == "audio"), None),
        )
    except (KeyError, TypeError, ValueError, ValidationError) as exc:
        raise MediaToolError(
            "ffprobe output could not be parsed", program="ffprobe", returncode=0
        ) from exc


def probe_media(tools: MediaTools, path: Path) -> MediaProbe:
    result = run_tool(
        tools,
        [tools.ffprobe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams",
         str(path)],
        timeout_s=_PROBE_TIMEOUT_S,
    )  # fmt: skip
    return parse_probe(result.stdout)


def parse_loudnorm(stderr_tail: str) -> dict[str, str]:
    """The JSON block loudnorm prints at the end of a measurement pass."""
    start, end = stderr_tail.rfind("{"), stderr_tail.rfind("}")
    if start < 0 or end < start:
        raise MediaToolError("loudness measurement missing", program="ffmpeg", returncode=0)
    try:
        data = json.loads(stderr_tail[start : end + 1])
    except ValueError as exc:
        raise MediaToolError(
            "loudness measurement unreadable", program="ffmpeg", returncode=0
        ) from exc
    if not isinstance(data, dict):
        raise MediaToolError("loudness measurement unreadable", program="ffmpeg", returncode=0)
    return {str(k): str(v) for k, v in data.items()}


def _loudness(values: dict[str, str]) -> Loudness:
    try:
        return Loudness(
            integrated_lufs=float(values["input_i"]),
            true_peak_dbtp=float(values["input_tp"]),
            lra_lu=float(values["input_lra"]),
            threshold_lufs=float(values["input_thresh"]),
            target_offset_lu=float(values["target_offset"]),
        )
    except (KeyError, ValueError) as exc:
        # Silence measures as "-inf", which float() accepts; a missing key does not.
        raise MediaToolError(
            "loudness measurement incomplete", program="ffmpeg", returncode=0
        ) from exc


def measure_loudness(
    tools: MediaTools, path: Path, *, target_lufs: float, true_peak_dbtp: float
) -> Loudness:
    """Integrated loudness, true peak and range of the first audio stream of `path`."""
    result = run_tool(
        tools,
        [tools.ffmpeg, "-nostdin", "-hide_banner", "-nostats", "-i", str(path), "-map", "0:a:0",
         "-af", f"loudnorm=I={target_lufs}:TP={true_peak_dbtp}:LRA=11:print_format=json",
         "-f", "null", "-"],
    )  # fmt: skip
    return _loudness(parse_loudnorm(result.stderr_tail))
