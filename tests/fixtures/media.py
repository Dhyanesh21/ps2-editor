"""Tiny test clips made by ffmpeg, so no binary media is committed."""

import subprocess
from pathlib import Path

_VIDEO_CFR = ["-f", "lavfi", "-i", "testsrc=d=3:s=320x240:r=30000/1001"]
# 1 s tone, 1 s silence, 1 s tone: the silence is known to span about 1000-2000 ms.
_AUDIO = [
    "-f", "lavfi", "-i", "sine=f=440:d=1",
    "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono:d=1",
    "-f", "lavfi", "-i", "sine=f=440:d=1",
]  # fmt: skip
_CONCAT = "[1:a][2:a][3:a]concat=n=3:v=0:a=1[a]"


def _ffmpeg(*args: str) -> None:
    subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-y", *args],
        check=True,
        capture_output=True,
        timeout=120,
    )


def make_av_clip(path: Path) -> Path:
    """3 s, 29.97 fps, constant frame rate, with the tone-silence-tone audio."""
    _ffmpeg(
        *_VIDEO_CFR, *_AUDIO,
        "-filter_complex", _CONCAT, "-map", "0:v", "-map", "[a]",
        "-pix_fmt", "yuv420p", str(path),
    )  # fmt: skip
    return path


def make_silent_video_clip(path: Path) -> Path:
    """Video only: no audio stream at all."""
    _ffmpeg(*_VIDEO_CFR, "-pix_fmt", "yuv420p", str(path))
    return path


def make_vfr_clip(path: Path) -> Path:
    """True variable frame rate: 3 of every 10 frames dropped, timestamps keep their gaps."""
    _ffmpeg(
        "-f", "lavfi", "-i", "testsrc=d=3:s=320x240:r=30",
        "-f", "lavfi", "-i", "sine=f=440:d=3",
        "-vf", "select='lt(mod(n,10),7)'", "-fps_mode", "vfr",
        "-pix_fmt", "yuv420p", "-shortest", str(path),
    )  # fmt: skip
    return path


def make_not_media(path: Path) -> Path:
    path.write_bytes(b"this is not a video file\x00\x01\x02" * 50)
    return path


def make_late_audio_clip(path: Path) -> Path:
    """Tone-silence-tone audio that starts 0.5 s after the first video frame."""
    _ffmpeg(
        *_VIDEO_CFR,
        "-itsoffset", "0.5", "-f", "lavfi", "-i", "sine=f=440:d=1",
        "-itsoffset", "0.5", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono:d=1",
        "-itsoffset", "0.5", "-f", "lavfi", "-i", "sine=f=440:d=1",
        "-filter_complex", _CONCAT, "-map", "0:v", "-map", "[a]",
        "-pix_fmt", "yuv420p", str(path),
    )  # fmt: skip
    return path


def make_early_audio_clip(path: Path) -> Path:
    """Audio starts at 0 but the first video frame is at 0.5 s: audio leads by 500 ms."""
    _ffmpeg(
        "-itsoffset", "0.5", "-f", "lavfi", "-i", "testsrc=d=3:s=320x240:r=30000/1001",
        "-f", "lavfi", "-i", "sine=f=440:d=3",
        "-pix_fmt", "yuv420p", "-shortest", str(path),
    )  # fmt: skip
    return path


def make_vfr_late_audio_clip(path: Path) -> Path:
    """Variable frame rate AND audio 0.5 s late: the working copy must keep the clocks aligned."""
    _ffmpeg(
        "-f", "lavfi", "-i", "testsrc=d=3:s=320x240:r=30",
        "-itsoffset", "0.5", "-f", "lavfi", "-i", "sine=f=440:d=3",
        "-vf", "select='lt(mod(n,10),7)'", "-fps_mode", "vfr",
        "-pix_fmt", "yuv420p", str(path),
    )  # fmt: skip
    return path
