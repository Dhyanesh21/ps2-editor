"""Sync check (M5): ffprobe on a finished render, against the timeline it was made from.

Three things are measured, all in frames of the timeline's own frame rate:
  - video length: frames in the file minus `timeline.duration.out_frames` (an exact count),
  - audio length: the audio stream's duration minus the timeline's duration,
  - A/V offset: where the audio starts minus where the picture starts.
Any of them over LIMIT_FRAMES fails the render with RENDER_SYNC_FAILED. The numbers are returned
so the manifest can record how close each render was.
"""

import json
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Any

from app.engine.models import Timeline
from app.media.errors import MediaError
from app.media.probe import DEFAULT_TIMEOUT_S, _run_ffprobe

LIMIT_FRAMES = 1
FAILED = "RENDER_SYNC_FAILED"


@dataclass(frozen=True)
class SyncReport:
    expected_frames: int
    video_frames: int
    video_length_diff_frames: int  # file minus timeline; negative = the file is short
    audio_length_diff_frames: Fraction | None  # None: no audio stream
    av_offset_frames: Fraction | None  # audio start minus video start; None: no audio stream

    @property
    def length_diff_frames(self) -> Fraction:
        """The larger of the video and audio length differences, as a size."""
        diffs = [abs(Fraction(self.video_length_diff_frames))]
        if self.audio_length_diff_frames is not None:
            diffs.append(abs(self.audio_length_diff_frames))
        return max(diffs)

    @property
    def ok(self) -> bool:
        offset = abs(self.av_offset_frames) if self.av_offset_frames is not None else Fraction(0)
        return self.length_diff_frames <= LIMIT_FRAMES and offset <= LIMIT_FRAMES

    def as_manifest(self) -> dict[str, Any]:
        """Plain JSON numbers for manifest.json. These are measurements for reading, not values
        the engine computes with, so a float is fine here."""

        def number(value: Fraction | None) -> float | None:
            return None if value is None else round(float(value), 3)

        return {
            "ok": self.ok,
            "limit_frames": LIMIT_FRAMES,
            "expected_frames": self.expected_frames,
            "video_frames": self.video_frames,
            "video_length_diff_frames": self.video_length_diff_frames,
            "audio_length_diff_frames": number(self.audio_length_diff_frames),
            "length_diff_frames": number(self.length_diff_frames),
            "av_offset_frames": number(self.av_offset_frames),
        }


def _target(path: Path) -> str:
    return f"file:{path}"  # keeps a name like "-x.mp4" from being read as an option


def count_video_frames(path: Path, timeout_s: int = DEFAULT_TIMEOUT_S) -> int:
    out = _run_ffprobe(
        ["-count_frames", "-select_streams", "v:0", "-show_entries", "stream=nb_read_frames",
         "-of", "csv=p=0", "-i", _target(path)],
        timeout_s,
    )  # fmt: skip
    try:
        return int(out.strip().rstrip(","))
    except ValueError:
        raise MediaError(
            "MEDIA_TOOL_FAILED", "ffprobe gave an unreadable frame count", True
        ) from None


def _streams(path: Path, timeout_s: int) -> dict[str, dict[str, Any]]:
    raw = _run_ffprobe(
        ["-show_entries", "stream=codec_type,start_time,duration", "-of", "json",
         "-i", _target(path)],
        timeout_s,
    )  # fmt: skip
    try:
        streams: list[dict[str, Any]] = json.loads(raw).get("streams", [])
    except ValueError:
        raise MediaError("MEDIA_TOOL_FAILED", "ffprobe gave an unreadable answer", True) from None
    return {s["codec_type"]: s for s in streams if "codec_type" in s}


def _seconds(stream: dict[str, Any], field: str) -> Fraction:
    try:
        return Fraction(str(stream[field]))
    except (KeyError, ValueError, ZeroDivisionError):
        return Fraction(0)  # "N/A": no start time given, so it begins at 0


def measure(output: Path, timeline: Timeline, timeout_s: int = DEFAULT_TIMEOUT_S) -> SyncReport:
    fps = Fraction(timeline.source.fps.num, timeline.source.fps.den)
    expected = timeline.duration.out_frames
    frames = count_video_frames(output, timeout_s)
    streams = _streams(output, timeout_s)

    audio_diff: Fraction | None = None
    offset: Fraction | None = None
    audio = streams.get("audio")
    if audio is not None:
        audio_diff = (_seconds(audio, "duration") * fps) - expected
        video = streams.get("video", {})
        offset = (_seconds(audio, "start_time") - _seconds(video, "start_time")) * fps
    return SyncReport(expected, frames, frames - expected, audio_diff, offset)


def check(output: Path, timeline: Timeline, timeout_s: int = DEFAULT_TIMEOUT_S) -> SyncReport:
    """Measure, and raise RENDER_SYNC_FAILED (not retryable: the same render fails again)."""
    report = measure(output, timeline, timeout_s)
    if not report.ok:
        raise MediaError(
            FAILED,
            f"The render is off by more than {LIMIT_FRAMES} frame: "
            f"length {float(report.length_diff_frames):.2f} frames, "
            f"audio offset {float(report.av_offset_frames or 0):.2f} frames",
            False,
        )
    return report
