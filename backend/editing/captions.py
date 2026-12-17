"""Word-level captions: cues from aligned words, SRT/VTT export and burned-in cue images.

Captions are drawn with Pillow (D-042), not libass: every cue becomes a transparent PNG
of the caption band, laid out inside the Shorts safe zone, and the editor overlays them
as one image track. Pillow's built-in font (Aileron Regular, CC0) is used, so no font file
is shipped or downloaded. The exact pixel box of every drawn cue is returned so the
safe-zone check validates what was actually rendered.

Cue text is narration (model output or owner text): it is only ever drawn as pixels or
written into caption files after control characters are removed. It never reaches a
command line or a file name.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
from pydantic import BaseModel, ConfigDict

from backend.providers.base import WordTiming

FRAME_WIDTH = 1080
FRAME_HEIGHT = 1920
CAPTION_STYLE_VERSION = 1
FONT_NAME = "Aileron Regular (Pillow built-in, CC0)"

MAX_CUE_WORDS = 3
MAX_CUE_CHARS = 24
MAX_CUE_MS = 2400
MIN_CUE_MS = 300
# A gap shorter than this between two cues is closed, so captions do not flicker.
BRIDGE_GAP_MS = 250

_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_BREAK_AFTER = (".", ",", "!", "?", ";", ":")


@dataclass(frozen=True, slots=True)
class Box:
    left: int
    top: int
    right: int
    bottom: int

    def inside(self, other: Box) -> bool:
        return (
            self.left >= other.left
            and self.top >= other.top
            and self.right <= other.right
            and self.bottom <= other.bottom
        )


# YouTube Shorts overlays its title, channel and description at the bottom, the action
# buttons along the right edge and the search/menu bar at the top. Burned-in text stays
# inside this box (1080x1920 frame) so none of it is hidden.
SAFE_ZONE = Box(left=72, top=240, right=912, bottom=1440)
# The caption band: the lower part of the safe zone, clear of faces in the centre.
BAND = Box(left=SAFE_ZONE.left, top=1060, right=SAFE_ZONE.right, bottom=1400)


class CaptionCue(BaseModel):
    model_config = ConfigDict(frozen=True)

    index: int
    start_ms: int
    end_ms: int
    text: str


def clean_text(text: str) -> str:
    return " ".join(_CONTROL.sub(" ", text).split())


def build_cues(words: Sequence[WordTiming], *, total_ms: int) -> list[CaptionCue]:
    """Group aligned words into short, readable cues (at most 3 words, ~2.4 s each)."""
    groups: list[list[WordTiming]] = []
    current: list[WordTiming] = []
    for word in words:
        if not clean_text(word.text):
            continue
        candidate = [*current, word]
        text = " ".join(clean_text(w.text) for w in candidate)
        too_long = (
            len(candidate) > MAX_CUE_WORDS
            or len(text) > MAX_CUE_CHARS
            or word.end_ms - candidate[0].start_ms > MAX_CUE_MS
        )
        if current and too_long:
            groups.append(current)
            candidate = [word]
        current = candidate
        if word.text.rstrip().endswith(_BREAK_AFTER):
            groups.append(current)
            current = []
    if current:
        groups.append(current)
    cues: list[CaptionCue] = []
    for index, group in enumerate(groups):
        start = max(0, group[0].start_ms)
        end = min(total_ms, max(group[-1].end_ms, start + MIN_CUE_MS))
        cues.append(
            CaptionCue(
                index=index,
                start_ms=start,
                end_ms=end,
                text=" ".join(clean_text(w.text) for w in group),
            )
        )
    # Monotonic, non-overlapping, small gaps bridged.
    fixed: list[CaptionCue] = []
    for i, cue in enumerate(cues):
        start = max(cue.start_ms, fixed[-1].end_ms if fixed else 0)
        end = cue.end_ms
        if i + 1 < len(cues):
            following = cues[i + 1].start_ms
            end = following if following - end < BRIDGE_GAP_MS else min(end, following)
        if end - start < 1:
            continue
        fixed.append(CaptionCue(index=len(fixed), start_ms=start, end_ms=end, text=cue.text))
    return fixed


def _timestamp(ms: int, separator: str) -> str:
    hours, rest = divmod(ms, 3_600_000)
    minutes, rest = divmod(rest, 60_000)
    seconds, millis = divmod(rest, 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}{separator}{millis:03d}"


def _file_text(text: str) -> str:
    # "-->" is the cue-timing separator in both formats; blank lines end a cue.
    return clean_text(text).replace("-->", "->")


def to_srt(cues: Sequence[CaptionCue]) -> str:
    blocks = [
        f"{i + 1}\n{_timestamp(c.start_ms, ',')} --> {_timestamp(c.end_ms, ',')}\n"
        f"{_file_text(c.text)}\n"
        for i, c in enumerate(cues)
    ]
    return "\n".join(blocks)


def to_vtt(cues: Sequence[CaptionCue]) -> str:
    blocks = [
        f"{_timestamp(c.start_ms, '.')} --> {_timestamp(c.end_ms, '.')}\n"
        f"{_file_text(c.text).replace('&', '&amp;').replace('<', '&lt;')}\n"
        for c in cues
    ]
    return "WEBVTT\n\n" + "\n".join(blocks)


# ----------------------------------------------------------------------------- drawing
_FONT_SIZES = (76, 68, 60, 52, 46)
_PAD_X, _PAD_Y = 28, 18
_STROKE = 5


def _width(font: ImageFont.FreeTypeFont, text: str) -> int:
    return int(font.getbbox(text, stroke_width=_STROKE)[2])


def _wrap(font: ImageFont.FreeTypeFont, text: str, max_width: int) -> list[str]:
    """Greedy word wrap by measured width; a word wider than a line is broken."""
    lines: list[str] = []
    current = ""
    for word in text.split():
        candidate = f"{current} {word}".strip()
        if _width(font, candidate) <= max_width:
            current = candidate
            continue
        if current:
            lines.append(current)
        rest = word
        while _width(font, rest) > max_width:
            cut = len(rest) - 1
            while cut > 1 and _width(font, rest[:cut]) > max_width:
                cut -= 1
            lines.append(rest[:cut])
            rest = rest[cut:]
        current = rest
    if current:
        lines.append(current)
    return lines or [""]


def _ellipsize(font: ImageFont.FreeTypeFont, text: str, max_width: int) -> str:
    while text and _width(font, text + "…") > max_width:
        text = text[:-1]
    return text + "…"


def _layout(text: str) -> tuple[ImageFont.FreeTypeFont, list[str], int, int]:
    """The largest font size at which the text fits the band in at most two lines.

    Cues are short (MAX_CUE_WORDS, MAX_CUE_CHARS), so this nearly always fits; a freak
    token is shortened with an ellipsis at the smallest size rather than failing the render
    (the SRT/VTT files keep the full text).
    """
    band_width, band_height = BAND.right - BAND.left, BAND.bottom - BAND.top
    max_text = band_width - 2 * _PAD_X
    font: ImageFont.FreeTypeFont | None = None
    lines = [""]
    for size in _FONT_SIZES:
        loaded = ImageFont.load_default(size=size)
        if not isinstance(loaded, ImageFont.FreeTypeFont):  # pragma: no cover - no FreeType
            raise TypeError("Pillow was built without FreeType support")
        font = loaded
        lines = _wrap(font, text, max_text)
        if len(lines) <= 2:
            break
    if font is None:  # pragma: no cover - _FONT_SIZES is a non-empty constant
        raise ValueError("no caption font sizes")
    if len(lines) > 2:
        lines = [lines[0], _ellipsize(font, lines[1], max_text)]
    line_height = int(int(font.size) * 1.22)
    width = max(_width(font, line) for line in lines) + 2 * _PAD_X
    height = line_height * len(lines) + 2 * _PAD_Y
    if width > band_width or height > band_height:  # pragma: no cover - sizes are chosen to fit
        raise ValueError("caption text does not fit the caption band")
    return font, lines, width, height


def render_cue(text: str, destination: Path) -> Box:
    """Draw one cue as a transparent PNG of the caption band; return its frame box."""
    band_width, band_height = BAND.right - BAND.left, BAND.bottom - BAND.top
    font, lines, width, height = _layout(clean_text(text))
    size = int(font.size)
    image = Image.new("RGBA", (band_width, band_height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    left = (band_width - width) // 2
    top = band_height - height  # bottom-aligned within the band
    draw.rounded_rectangle((left, top, left + width, top + height), radius=22, fill=(0, 0, 0, 150))
    line_height = int(size * 1.22)
    for row, line in enumerate(lines):
        draw.text(
            (band_width // 2, top + _PAD_Y + row * line_height),
            line,
            font=font,
            fill=(255, 255, 255, 255),
            anchor="ma",
            stroke_width=_STROKE,
            stroke_fill=(0, 0, 0, 255),
        )
    image.save(destination, format="PNG", compress_level=6)
    return Box(
        left=BAND.left + left,
        top=BAND.top + top,
        right=BAND.left + left + width,
        bottom=BAND.top + top + height,
    )


MOCK_BADGE_TEXT = "MOCK · test render"


def render_mock_badge(destination: Path) -> Box:
    """A red MOCK pill, drawn at the top-left corner of the safe zone (D-042)."""
    font = ImageFont.load_default(size=40)
    width = int(font.getlength(MOCK_BADGE_TEXT)) + 2 * _PAD_X
    height = int(40 * 1.2) + 2 * 12
    image = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((0, 0, width - 1, height - 1), radius=14, fill=(220, 30, 60, 235))
    draw.text((width // 2, height // 2), MOCK_BADGE_TEXT, font=font, fill="white", anchor="mm")
    image.save(destination, format="PNG")
    return Box(SAFE_ZONE.left, SAFE_ZONE.top, SAFE_ZONE.left + width, SAFE_ZONE.top + height)


def blank_band(destination: Path) -> None:
    Image.new("RGBA", (BAND.right - BAND.left, BAND.bottom - BAND.top), (0, 0, 0, 0)).save(
        destination, format="PNG"
    )


@dataclass(frozen=True, slots=True)
class CueTrack:
    concat_file: Path
    boxes: tuple[Box, ...]


def write_cue_track(cues: Sequence[CaptionCue], workdir: Path, *, total_ms: int) -> CueTrack:
    """Cue images plus an ffconcat list that shows each one for exactly its cue time.

    File names are generated here (never derived from text) and are relative to the list,
    so the concat demuxer's safe mode accepts them.
    """
    workdir.mkdir(parents=True, exist_ok=True)
    blank_band(workdir / "blank.png")
    lines = ["ffconcat version 1.0"]
    boxes: list[Box] = []
    cursor = 0
    for cue in cues:
        if cue.start_ms > cursor:
            lines += ["file blank.png", f"duration {(cue.start_ms - cursor) / 1000:.3f}"]
        name = f"cue_{cue.index:04d}.png"
        boxes.append(render_cue(cue.text, workdir / name))
        lines += [f"file {name}", f"duration {(cue.end_ms - cue.start_ms) / 1000:.3f}"]
        cursor = cue.end_ms
    lines += ["file blank.png", f"duration {max(40, total_ms - cursor) / 1000:.3f}"]
    # The concat demuxer ignores the last entry's duration; repeat it so it is honoured.
    lines.append("file blank.png")
    concat_file = workdir / "captions.ffconcat"
    concat_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return CueTrack(concat_file=concat_file, boxes=tuple(boxes))


def safe_zone_violations(boxes: Sequence[Box]) -> list[str]:
    return [
        f"cue {i}: box ({b.left},{b.top})-({b.right},{b.bottom}) leaves the safe zone"
        for i, b in enumerate(boxes)
        if not b.inside(SAFE_ZONE)
    ]
