"""Captions (M2, M5): timeline captions -> ASS (burned in), SRT and VTT (exported).

ASS is used for burn-in because it carries the look (font, color, size, position) and is drawn
by libass inside the filter graph. SRT and VTT carry text and times only; players style them.

A caption's times are its output frames, which replay() computed from its words. Hidden captions
(`status == "hidden"`, null frames) are skipped everywhere; their words were cut.
"""

from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from app.engine.models import CaptionStyle, Timeline, TimelineCaption, TimelineWarning
from app.engine.timemap import frame_to_ms

UNKNOWN_COLOR = "CAPTION_COLOR_UNKNOWN"
_JOINER = "⁠"  # keeps a user's backslash from starting an ASS escape such as \N


@dataclass(frozen=True)
class Preset:
    font: str
    bold: bool
    color: str
    size: str  # s | m | l | xl
    position: str  # bottom | middle | top


PRESETS: dict[str, Preset] = {
    "social": Preset("DejaVu Sans", True, "white", "l", "middle"),
    "podcast": Preset("DejaVu Sans", False, "white", "m", "bottom"),
}

# Font height as a whole percent of the video height (integer maths: a size, not a time).
_SIZE_PERCENT = {"s": 4, "m": 6, "l": 8, "xl": 11}
_ALIGNMENT = {"bottom": 2, "middle": 5, "top": 8}  # ASS numpad alignment, bottom/centre/top
_COLORS = {
    "white": (255, 255, 255), "black": (0, 0, 0), "red": (255, 0, 0), "green": (0, 200, 0),
    "blue": (0, 90, 255), "yellow": (255, 230, 0), "orange": (255, 140, 0),
    "purple": (150, 60, 220), "pink": (255, 105, 180), "cyan": (0, 220, 220),
    "magenta": (255, 0, 255), "gray": (140, 140, 140), "grey": (140, 140, 140),
}  # fmt: skip


_STYLE_FORMAT = (
    "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
    "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
    "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding"
)


@dataclass(frozen=True)
class AssFile:
    text: str
    warnings: list[TimelineWarning]


def visible_captions(timeline: Timeline) -> list[TimelineCaption]:
    """Captions that play, earliest first. Hidden ones, and any with no frames to show, are out."""
    shown = [
        c
        for c in timeline.captions
        if c.status != "hidden"
        and c.out_in_frame is not None
        and c.out_out_frame is not None
        and c.out_out_frame > c.out_in_frame
    ]
    return sorted(shown, key=lambda c: (c.out_in_frame or 0, c.caption_id))


def _fps(timeline: Timeline) -> Fraction:
    return Fraction(timeline.source.fps.num, timeline.source.fps.den)


# ---------- times ----------
def ass_centiseconds(frame: int, fps: Fraction) -> int:
    """Start time of `frame` in whole centiseconds, ROUNDED DOWN (ASS cannot store finer).

    Down, not half up: libass shows a caption when start <= frame time < end. A start rounded up
    could pass the frame's own time and show the caption one frame late. Rounded down it is
    never later than the frame, and it is always less than 10 ms earlier, so the frame before
    (33 ms or more away at any rate under 100 fps) still does not show it. The same holds for
    the end time. Integer maths only: floor(frame * 100 * den / num).
    """
    return (frame * 100 * fps.denominator) // fps.numerator


def _ass_time(frame: int, fps: Fraction) -> str:
    cs = ass_centiseconds(frame, fps)
    return f"{cs // 360_000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def _clock(frame: int, fps: Fraction, sep: str) -> str:
    # SRT/VTT hold milliseconds, so the engine's own output-time rule (half up) is used as is.
    ms = frame_to_ms(frame, fps)
    return (
        f"{ms // 3_600_000:02d}:{ms // 60_000 % 60:02d}:{ms // 1000 % 60:02d}{sep}{ms % 1000:03d}"
    )


# ---------- ASS ----------
def parse_color(text: str | None) -> tuple[int, int, int] | None:
    """A color name or #RRGGBB -> (r, g, b); None when it is not one we know."""
    if not text:
        return None
    word = text.strip().lower()
    if word in _COLORS:
        return _COLORS[word]
    if len(word) == 7 and word[0] == "#":
        try:
            return int(word[1:3], 16), int(word[3:5], 16), int(word[5:7], 16)
        except ValueError:
            return None
    return None


def _bgr(rgb: tuple[int, int, int]) -> str:
    r, g, b = rgb
    return f"{b:02X}{g:02X}{r:02X}"


def _ass_text(text: str) -> str:
    """Make a caption's words safe inside a Dialogue line: shown as typed, never parsed."""
    text = text.replace("\\", "\\" + _JOINER).replace("{", "\\{").replace("}", "\\}")
    lines = [line.strip() for line in text.replace("\r", "").split("\n")]
    return "\\N".join(line for line in lines if line)


def _tags(
    style: CaptionStyle, preset: Preset, height: int, caption: TimelineCaption
) -> tuple[str, list[TimelineWarning]]:
    size = style.size or preset.size
    position = style.position or preset.position
    tags = f"\\an{_ALIGNMENT[position]}\\fs{height * _SIZE_PERCENT[size] // 100}"
    warnings: list[TimelineWarning] = []
    if style.color is not None:
        rgb = parse_color(style.color)
        if rgb is None:  # keep the preset's color, and say so
            warnings.append(
                TimelineWarning(
                    code=UNKNOWN_COLOR,
                    message=f"{caption.caption_id}: color not recognised, preset color used",
                    group_id=caption.group_id,
                )
            )
        else:
            tags += f"\\c&H{_bgr(rgb)}&"
    if style.font:
        tags += f"\\fn{style.font}"
    return "{" + tags + "}", warnings


def to_ass(timeline: Timeline, preset: str) -> AssFile:
    """The whole .ass file. The preset gives the base style; a caption's own style overrides it."""
    if preset not in PRESETS:
        raise ValueError(f"unknown caption preset {preset!r}")
    base = PRESETS[preset]
    width, height = timeline.source.width, timeline.source.height
    fps = _fps(timeline)
    size = height * _SIZE_PERCENT[base.size] // 100
    color = parse_color(base.color) or (255, 255, 255)
    style = (
        f"Style: Default,{base.font},{size},&H00{_bgr(color)},&H00{_bgr(color)},&H00000000,"
        f"&H80000000,{-1 if base.bold else 0},0,0,0,100,100,0,0,1,{max(1, size // 12)},0,"
        f"{_ALIGNMENT[base.position]},{width // 20},{width // 20},{height // 20},1"
    )
    lines = [
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {width}",
        f"PlayResY: {height}",
        "WrapStyle: 0",
        "ScaledBorderAndShadow: yes",
        "",
        "[V4+ Styles]",
        _STYLE_FORMAT,
        style,
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    warnings: list[TimelineWarning] = []
    for cap in visible_captions(timeline):
        assert cap.out_in_frame is not None and cap.out_out_frame is not None
        tags, found = _tags(cap.style, base, height, cap)
        warnings += found
        lines.append(
            f"Dialogue: 0,{_ass_time(cap.out_in_frame, fps)},{_ass_time(cap.out_out_frame, fps)},"
            f"Default,,0,0,0,,{tags}{_ass_text(cap.text)}"
        )
    return AssFile("\n".join(lines) + "\n", warnings)


# ---------- SRT / VTT ----------
def _plain(text: str) -> str:
    """Lines of the caption with no blank line in it (a blank line ends a cue)."""
    lines = [line.strip() for line in text.replace("\r", "").split("\n")]
    return "\n".join(line for line in lines if line)


def to_srt(timeline: Timeline) -> str:
    fps = _fps(timeline)
    cues = []
    for number, cap in enumerate(visible_captions(timeline), start=1):
        assert cap.out_in_frame is not None and cap.out_out_frame is not None
        cues.append(
            f"{number}\n{_clock(cap.out_in_frame, fps, ',')} --> "
            f"{_clock(cap.out_out_frame, fps, ',')}\n{_plain(cap.text)}\n"
        )
    return "\n".join(cues)


def to_vtt(timeline: Timeline) -> str:
    fps = _fps(timeline)
    cues = ["WEBVTT\n"]
    for cap in visible_captions(timeline):
        assert cap.out_in_frame is not None and cap.out_out_frame is not None
        text = _plain(cap.text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        cues.append(
            f"{_clock(cap.out_in_frame, fps, '.')} --> {_clock(cap.out_out_frame, fps, '.')}\n"
            f"{text}\n"
        )
    return "\n".join(cues)


# ---------- burn-in ----------
def subtitles_filter(ass_path: Path) -> str:
    """The `subtitles` filter for an .ass file, escaped for both levels ffmpeg parses.

    Level 1 is the option value (`\\`, `'`, `:`); level 2 is the filter graph (`\\`, `'`, `[`,
    `]`, `,`, `;`). Either level alone breaks on a path like "my videos/it's: 1.ass".
    """
    value = str(ass_path).replace("\\", "\\\\").replace("'", "\\'").replace(":", "\\:")
    for char in ("\\", "'", "[", "]", ",", ";"):
        value = value.replace(char, "\\" + char)
    return f"subtitles=filename={value}"
