"""Turn an uploaded video into what the rest of intake needs, without touching the original.

Outputs go to a directory the caller names (no hidden temp dirs). A variable-frame-rate file
gets a constant-frame-rate working copy so every later frame calculation is exact.
"""

import re
import subprocess
import wave
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from app.media.config import MediaSettings
from app.media.errors import MediaError
from app.media.probe import ProbeResult, probe, seconds_to_ms

STANDARD_RATES = tuple(
    Fraction(n, d) for n, d in ((24000, 1001), (24, 1), (25, 1), (30000, 1001), (30, 1),
                                (50, 1), (60000, 1001), (60, 1))
)  # fmt: skip
VFR_WARNING = "VFR_NORMALISED"
AUDIO_OFFSET_WARNING = "AUDIO_OFFSET_ALIGNED"
REQUIRED_ENCODERS = ("libx264", "aac")

_START = re.compile(r"silence_start: (-?[0-9.]+)")
_END = re.compile(r"silence_end: (-?[0-9.]+)")
_ENCODER = re.compile(r"^\s*[AVS][A-Za-z.]{5}\s+(\S+)", re.MULTILINE)


@dataclass(frozen=True)
class SilenceSpan:
    start_ms: int
    end_ms: int


@dataclass(frozen=True)
class NormaliseResult:
    probe: ProbeResult
    working_video: Path  # the original path itself unless the file was variable frame rate
    wav_path: Path
    silences: tuple[SilenceSpan, ...]
    warnings: tuple[str, ...]


def snap_fps(fps: Fraction) -> Fraction:
    """Nearest standard rate. Some phone files report 600 or 90000, which is a bad work rate."""
    return min(STANDARD_RATES, key=lambda rate: (abs(rate - fps), rate))


def needs_alignment(offset_ms: int, fps: Fraction) -> bool:
    """Offsets under one frame are normal AAC start-up delay, not a sync problem."""
    return abs(offset_ms) * fps >= 1000


def _seconds(ms: int) -> str:
    return f"{ms // 1000}.{ms % 1000:03d}"


def alignment_filter(offset_ms: int) -> str | None:
    """ffmpeg audio filter that puts the audio on the video clock (t=0 at the first frame)."""
    if offset_ms > 0:  # audio starts late: pad the front with silence
        return f"adelay={offset_ms}:all=1"
    if offset_ms < 0:  # audio starts early: drop what played before the first frame
        return f"atrim=start={_seconds(-offset_ms)},asetpts=PTS-STARTPTS"
    return None


def parse_silencedetect(log: str, total_ms: int) -> list[SilenceSpan]:
    spans: list[SilenceSpan] = []
    start: int | None = None
    for line in log.splitlines():
        if found := _START.search(line):
            start = max(0, seconds_to_ms(found.group(1)))
        elif (found := _END.search(line)) and start is not None:
            spans.append(SilenceSpan(start, max(start, seconds_to_ms(found.group(1)))))
            start = None
    if start is not None:  # still silent when the file ends
        spans.append(SilenceSpan(start, max(start, total_ms)))
    return spans


def _no_audio() -> MediaError:
    return MediaError(
        "NO_AUDIO_TRACK",
        "This video has no audio track, so there is nothing to transcribe. Upload a video with sound.",
        False,
    )


def _run_ffmpeg(
    args: list[str], timeout_s: int, loglevel: str = "error"
) -> "subprocess.CompletedProcess[str]":
    """Run ffmpeg. Failures become MediaError, never a crash."""
    try:
        done = subprocess.run(
            ["ffmpeg", "-nostdin", "-v", loglevel, "-y", *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
    except FileNotFoundError:
        raise MediaError("MEDIA_TOOL_FAILED", "ffmpeg is not installed", True) from None
    except subprocess.TimeoutExpired:
        raise MediaError("MEDIA_TOOL_FAILED", "ffmpeg took too long", True) from None
    if done.returncode != 0:
        raise MediaError("MEDIA_TOOL_FAILED", "ffmpeg could not process the file", True)
    return done


def require_encoders(timeout_s: int = 600) -> None:
    """Fail with a clear message when this ffmpeg build cannot write the working copy."""
    listing = _run_ffmpeg(["-hide_banner", "-encoders"], timeout_s).stdout
    have = set(_ENCODER.findall(listing))
    if not set(REQUIRED_ENCODERS) <= have:
        raise MediaError(
            "MEDIA_TOOL_FAILED",
            "ffmpeg is missing the libx264 or aac encoder, so it cannot make a working copy",
            True,  # an operator can fix the install, then the same upload works
        )


def make_cfr_copy(src: Path, dest: Path, fps: Fraction, timeout_s: int = 600) -> Path:
    if dest.resolve() == src.resolve() or (dest.exists() and dest.samefile(src)):
        raise ValueError("refusing to write over the original file")
    dest.parent.mkdir(parents=True, exist_ok=True)
    require_encoders(timeout_s)
    _run_ffmpeg(
        ["-i", f"file:{src}", "-vf", f"fps={fps.numerator}/{fps.denominator}",
         "-fps_mode", "cfr", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
         "-pix_fmt", "yuv420p", "-c:a", "aac", f"file:{dest}"],
        timeout_s,
    )  # fmt: skip
    return dest


def extract_wav(
    src: Path, dest: Path, *, has_audio: bool, align_ms: int = 0, timeout_s: int = 600
) -> Path:
    """16 kHz mono 16-bit WAV, the shape speech-to-text wants.

    `align_ms` is the audio's offset from the first video frame; the WAV is shifted so that
    its t=0 is the video's t=0 and every time derived from it is on the video clock.
    """
    if not has_audio:
        raise _no_audio()
    dest.parent.mkdir(parents=True, exist_ok=True)
    shift = alignment_filter(align_ms)
    _run_ffmpeg(
        ["-i", f"file:{src}", "-vn", *(["-af", shift] if shift else []),
         "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", f"file:{dest}"],
        timeout_s,
    )  # fmt: skip
    return dest


def wav_duration_ms(wav_path: Path) -> int:
    with wave.open(str(wav_path)) as wav:
        return (wav.getnframes() * 1000 + wav.getframerate() // 2) // wav.getframerate()


def detect_silences(
    wav_path: Path, noise_db: int, min_ms: int, timeout_s: int = 600
) -> list[SilenceSpan]:
    min_seconds = f"{min_ms // 1000}.{min_ms % 1000:03d}"
    log = _run_ffmpeg(
        ["-i", f"file:{wav_path}", "-af", f"silencedetect=noise={noise_db}dB:d={min_seconds}",
         "-f", "null", "-"],
        timeout_s,
        loglevel="info",
    )  # fmt: skip
    return parse_silencedetect(log.stderr, wav_duration_ms(wav_path))


def normalise(src: Path, work_dir: Path, settings: MediaSettings | None = None) -> NormaliseResult:
    settings = settings or MediaSettings()
    timeout = settings.media_tool_timeout_s
    info = probe(src, timeout)
    if not info.has_audio:
        raise _no_audio()

    work_dir.mkdir(parents=True, exist_ok=True)
    warnings: list[str] = []
    working, clock = src, info  # `clock` describes the file the WAV is cut from
    if info.is_vfr:
        fps = snap_fps(info.fps)
        working = make_cfr_copy(src, work_dir / f"{src.stem}.cfr.mp4", fps, timeout)
        clock = probe(working, timeout)  # the re-encode can change where each stream starts
        warnings.append(VFR_WARNING)

    align_ms = clock.audio_offset_ms if needs_alignment(clock.audio_offset_ms, clock.fps) else 0
    if align_ms:
        warnings.append(AUDIO_OFFSET_WARNING)
    wav = extract_wav(
        working,
        work_dir / f"{src.stem}.16k.wav",
        has_audio=True,
        align_ms=align_ms,
        timeout_s=timeout,
    )
    silences = detect_silences(wav, settings.silence_noise_db, settings.silence_min_ms, timeout)
    return NormaliseResult(info, working, wav, tuple(silences), tuple(warnings))
