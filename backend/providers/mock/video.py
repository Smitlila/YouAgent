"""Mock image-to-video: an FFmpeg pan across the first frame (real H.264 MP4, no audio)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, ClassVar

from backend.budget.pricing import PriceUnit
from backend.editing.proc import MediaToolError, run_tool
from backend.providers.base import (
    MediaResult,
    ProviderCategory,
    ProviderError,
    ProviderErrorKind,
    ProviderJob,
    UsageReport,
    VideoRequest,
)
from backend.providers.mock.common import MockAdapter

FPS = 30
_OVERSCAN = 1.1


class MockVideo(MockAdapter):
    category = ProviderCategory.VIDEO
    asynchronous: ClassVar[bool] = True

    def features(self) -> dict[str, Any]:
        return {"mime_type": "video/mp4", "max_duration_s": 10, "fps": FPS, "audio": False}

    def estimate_usage(self, request: VideoRequest) -> UsageReport:
        return UsageReport(quantities={PriceUnit.SECOND: request.duration_s})

    def submit(self, request: VideoRequest, *, idempotency_key: str) -> ProviderJob:
        return self.submit_job(idempotency_key)

    def fetch_result(
        self, request: VideoRequest, job: ProviderJob, *, workdir: Path
    ) -> MediaResult:
        self.simulate_latency()
        if not request.first_frame.is_file():
            raise ProviderError(
                ProviderErrorKind.PERMANENT, "first frame is missing", provider=self.name
            )
        width, height, seconds = request.width, request.height, request.duration_s
        scaled_w = int(width * _OVERSCAN) // 2 * 2
        scaled_h = int(height * _OVERSCAN) // 2 * 2
        travel = f"(in_w-out_w)*t/{seconds}"
        x = f"(in_w-out_w)-{travel}" if request.seed % 2 else travel
        filters = (
            f"scale={scaled_w}:{scaled_h},"
            f"crop={width}:{height}:x='{x}':y='(in_h-out_h)/2',format=yuv420p"
        )
        output = workdir / "clip.mp4"
        tools = self._context.media_tools
        args = [
            tools.ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
            "-loop", "1", "-framerate", str(FPS), "-i", str(request.first_frame),
            "-t", str(seconds), "-vf", filters, "-r", str(FPS),
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "26",
            "-pix_fmt", "yuv420p", "-an", "-movflags", "+faststart", str(output),
        ]  # fmt: skip
        try:
            run_tool(tools, args)
        except MediaToolError as exc:
            raise ProviderError(
                ProviderErrorKind.PERMANENT,
                f"mock video encoding failed: {exc}",
                provider=self.name,
            ) from exc
        return MediaResult(
            path=output,
            mime_type="video/mp4",
            width=width,
            height=height,
            duration_ms=seconds * 1000,
            usage=self.estimate_usage(request),
        )
