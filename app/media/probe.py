"""Read the facts the rest of intake needs from a video file with ffprobe.

Frame rates are exact `Fraction`s and times are rounded to whole milliseconds once, half up,
with integer maths. Messages are fixed templates: raw ffprobe output can contain file paths.
"""

import itertools
import json
import math
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Any

from app.media.errors import MediaError

DEFAULT_TIMEOUT_S = 600


@dataclass(frozen=True)
class ProbeResult:
    duration_ms: int
    fps: Fraction
    width: int
    height: int
    has_audio: bool
    is_vfr: bool
    # Audio start minus first-video-frame time. Positive: audio starts late; negative: early.
    audio_offset_ms: int = 0


def parse_fraction(text: str) -> Fraction:
    """'30000/1001' -> Fraction(30000, 1001). Rejects '0/0', zero, negative and junk."""
    try:
        value = Fraction(text)
    except (ValueError, ZeroDivisionError):
        raise ValueError(f"not a usable rate: {text!r}") from None
    if value <= 0:
        raise ValueError(f"not a usable rate: {text!r}")
    return value


def seconds_to_ms(text: str) -> int:
    """Decimal seconds -> whole milliseconds, half up, exactly (no float)."""
    return math.floor(Fraction(text) * 1000 + Fraction(1, 2))


def audio_offset_ms(audio_start: Fraction, video_start: Fraction) -> int:
    """How far the audio starts after the first video frame, whole ms, half up."""
    return math.floor((audio_start - video_start) * 1000 + Fraction(1, 2))


def is_variable_frame_rate(timestamps: Sequence[Fraction], fps: Fraction) -> bool:
    """True when the gaps between frames are not uniform.

    A constant-rate file has equal gaps up to timestamp rounding; a dropped frame doubles one
    gap. The tolerance is 1 ms plus half a frame period, so rounding noise passes and a missing
    frame does not. Packets come in decode order (B-frames), so sort by time first.
    """
    ordered = sorted(timestamps)
    gaps = [later - earlier for earlier, later in itertools.pairwise(ordered)]
    if not gaps:
        return False
    typical = sorted(gaps)[len(gaps) // 2]
    tolerance = Fraction(1, 1000) + (1 / fps) / 2
    return any(abs(gap - typical) > tolerance for gap in gaps)


def _run_ffprobe(args: list[str], timeout_s: int) -> str:
    try:
        done = subprocess.run(
            ["ffprobe", "-v", "error", *args],
            stdin=subprocess.DEVNULL,  # ffprobe has no -nostdin flag; this keeps it off the tty
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
    except FileNotFoundError:
        raise MediaError("MEDIA_TOOL_FAILED", "ffprobe is not installed", True) from None
    except subprocess.TimeoutExpired:
        raise MediaError("MEDIA_TOOL_FAILED", "ffprobe took too long", True) from None
    if done.returncode < 0:
        raise MediaError("MEDIA_TOOL_FAILED", "ffprobe was stopped", True)
    if done.returncode != 0:
        raise MediaError("UNREADABLE_MEDIA", "The file could not be read as a video", False)
    return done.stdout


def _unreadable(why: str) -> MediaError:
    return MediaError("UNREADABLE_MEDIA", why, False)


def _duration_ms(video: dict[str, Any], container: dict[str, Any]) -> int:
    # The video stream's length defines the timeline; the container may include longer audio.
    for raw in (video.get("duration"), container.get("duration")):
        try:
            ms = seconds_to_ms(str(raw))
        except (ValueError, ZeroDivisionError):
            continue
        if ms >= 1:
            return ms
    raise _unreadable("The video has no usable duration")


def _start_time(stream: dict[str, Any]) -> Fraction:
    try:
        return Fraction(str(stream.get("start_time")))
    except (ValueError, ZeroDivisionError):
        return Fraction(0)  # "N/A": the container gave no start time, so assume it begins at 0


def _frame_times(target: str, timeout_s: int) -> list[Fraction]:
    out = _run_ffprobe(
        ["-select_streams", "v:0", "-show_entries", "packet=pts_time", "-of", "csv=p=0",
         "-i", target],
        timeout_s,
    )  # fmt: skip
    times: list[Fraction] = []
    for line in out.splitlines():
        try:
            times.append(Fraction(line.strip().rstrip(",")))
        except (ValueError, ZeroDivisionError):
            continue  # "N/A" or a blank line
    return times


def probe(path: Path, timeout_s: int = DEFAULT_TIMEOUT_S) -> ProbeResult:
    # "file:" stops a name like "-version.mp4" from being read as an ffprobe option.
    target = f"file:{path}"
    shown = "stream=codec_type,r_frame_rate,width,height,duration,start_time:format=duration"
    raw = _run_ffprobe(["-print_format", "json", "-show_entries", shown, "-i", target], timeout_s)
    try:
        info = json.loads(raw)
    except ValueError:
        raise MediaError("MEDIA_TOOL_FAILED", "ffprobe gave an unreadable answer", True) from None

    streams: list[dict[str, Any]] = info.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    if video is None:
        raise _unreadable("The file has no video stream")
    try:
        fps = parse_fraction(str(video.get("r_frame_rate", "")))
    except ValueError:
        raise _unreadable("The video has no usable frame rate") from None

    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    return ProbeResult(
        duration_ms=_duration_ms(video, info.get("format", {})),
        fps=fps,
        width=int(video.get("width", 0)),
        height=int(video.get("height", 0)),
        has_audio=audio is not None,
        is_vfr=is_variable_frame_rate(_frame_times(target, timeout_s), fps),
        audio_offset_ms=(
            0 if audio is None else audio_offset_ms(_start_time(audio), _start_time(video))
        ),
    )
