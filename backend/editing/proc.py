"""The only gateway for application subprocesses (CLAUDE.md, spec §09).

- The program must be one of the configured media tools (FFmpeg, ffprobe): an allow-list,
  so nothing derived from model output or user input can choose what runs.
- Arguments are an array (`shell=False`), stdin is closed, the environment is minimal and
  every call has a timeout. On timeout `subprocess.run` kills the child.
- Errors carry the program name, exit code and the tail of stderr, never the full
  argument list (which can contain scratch paths) and never stdout.
"""

from __future__ import annotations

import os

# The single audited subprocess gateway for application code (CLAUDE.md).
import subprocess  # nosec B404
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from backend.core.logging import get_logger
from backend.core.settings import Settings

log = get_logger(__name__)

_STDERR_TAIL = 2000


class MediaToolError(Exception):
    def __init__(self, message: str, *, program: str, returncode: int | None) -> None:
        super().__init__(message)
        self.program = program
        self.returncode = returncode


@dataclass(frozen=True, slots=True)
class ToolResult:
    stdout: bytes
    stderr_tail: str
    duration_s: float


@dataclass(frozen=True, slots=True)
class MediaTools:
    ffmpeg: str
    timeout_s: float
    ffprobe: str = "ffprobe"

    @classmethod
    def from_settings(cls, settings: Settings) -> MediaTools:
        return cls(
            ffmpeg=settings.ffmpeg_path,
            ffprobe=settings.ffprobe_path,
            timeout_s=float(settings.media_subprocess_timeout_s),
        )

    @property
    def allowed(self) -> frozenset[str]:
        return frozenset({self.ffmpeg, self.ffprobe})


def run_tool(
    tools: MediaTools,
    args: Sequence[str],
    *,
    timeout_s: float | None = None,
    cwd: Path | None = None,
) -> ToolResult:
    """Run an allow-listed media tool and return its output, or raise `MediaToolError`."""
    if not args or args[0] not in tools.allowed:
        raise MediaToolError("program is not an allowed media tool", program="?", returncode=None)
    if not all(isinstance(arg, str) for arg in args):
        raise MediaToolError("arguments must be strings", program=args[0], returncode=None)
    program = Path(args[0]).name
    limit = tools.timeout_s if timeout_s is None else timeout_s
    started = time.monotonic()
    try:
        # Allow-listed program, argument array, shell=False, minimal environment, timeout.
        completed = subprocess.run(  # noqa: S603  # nosec B603
            list(args),
            shell=False,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=limit,
            check=False,
            cwd=cwd,
            env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LC_ALL": "C"},
        )
    except subprocess.TimeoutExpired as exc:
        log.warning("media_tool_timeout", program=program, timeout_s=limit)
        raise MediaToolError(
            f"{program} timed out after {limit:.0f}s", program=program, returncode=None
        ) from exc
    except OSError as exc:
        raise MediaToolError(
            f"{program} could not start: {exc.strerror}", program=program, returncode=None
        ) from exc
    duration = time.monotonic() - started
    tail = completed.stderr.decode("utf-8", errors="replace")[-_STDERR_TAIL:]
    if completed.returncode != 0:
        log.warning("media_tool_failed", program=program, returncode=completed.returncode)
        raise MediaToolError(
            f"{program} exited with status {completed.returncode}: {tail[-300:].strip()}",
            program=program,
            returncode=completed.returncode,
        )
    return ToolResult(stdout=completed.stdout, stderr_tail=tail, duration_s=duration)
