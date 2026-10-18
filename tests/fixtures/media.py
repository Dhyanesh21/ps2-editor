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
    """Audio starts at 0 but the first video frame is at 0.5 s: audio leads by 500 ms.

    Made in two steps on purpose. `-itsoffset` on a video input that is being encoded is dropped by
    the MP4 muxer in ffmpeg 6.1 (Ubuntu 24.04, the CI runner): both streams then start at 0 and
    the clip has no offset at all. Copying already encoded streams keeps it in 6.1 and in 7 and 8.
    """
    video = path.with_name(f"{path.stem}.video.mp4")
    audio = path.with_name(f"{path.stem}.audio.m4a")
    _ffmpeg(
        "-f", "lavfi", "-i", "testsrc=d=3:s=320x240:r=30000/1001", "-pix_fmt", "yuv420p", str(video)
    )
    _ffmpeg("-f", "lavfi", "-i", "sine=f=440:d=3", "-c:a", "aac", str(audio))
    _ffmpeg(
        "-itsoffset", "0.5", "-i", str(video), "-i", str(audio),
        "-map", "0:v", "-map", "1:a", "-c", "copy", "-shortest", str(path),
    )  # fmt: skip
    video.unlink()
    audio.unlink()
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


# Beep-and-flash: every 30th frame starts a 3-frame white flash and a 1 kHz beep of the same
# length, so the picture and the sound of each pair start together. At 30000/1001 fps 30 frames
# are 1.001 s, so "every second" is exact in frames at both rates the tests use.
BEEP_PERIOD_FRAMES = 30
BEEP_LENGTH_FRAMES = 3


def make_beep_flash_clip(
    path: Path, *, seconds: int = 8, fps: tuple[int, int] = (30000, 1001), with_audio: bool = True
) -> Path:
    num, den = fps
    frames = seconds * BEEP_PERIOD_FRAMES  # whole 30-frame blocks, so the timeline's math is exact
    period_s = f"{BEEP_PERIOD_FRAMES}*{den}/{num}"
    beep_s = f"{BEEP_LENGTH_FRAMES}*{den}/{num}"
    flash = (
        f"color=c=black:s=160x120:r={num}/{den}:d={seconds + 1},"
        f"drawbox=x=0:y=0:w=160:h=120:t=fill:color=white"
        f":enable='lt(mod(n,{BEEP_PERIOD_FRAMES}),{BEEP_LENGTH_FRAMES})'"
    )
    args = ["-f", "lavfi", "-i", flash]
    if with_audio:
        gate = f"if(lt(mod(t,{period_s}),{beep_s}),1,0)"
        args += ["-f", "lavfi", "-i", f"sine=f=1000:r=48000:d={seconds + 1}"]
        args += ["-af", f"volume=eval=frame:volume='{gate}'", "-c:a", "aac"]
    _ffmpeg(*args, "-frames:v", str(frames), "-pix_fmt", "yuv420p", str(path))
    return path


def make_black_clip(path: Path, *, frames: int, fps: tuple[int, int] = (30000, 1001)) -> Path:
    """Plain black video with a silent-free sine track, for checking where burned-in text shows."""
    num, den = fps
    _ffmpeg(
        "-f", "lavfi", "-i", f"color=c=black:s=160x120:r={num}/{den}:d={frames * den // num + 2}",
        "-f", "lavfi", "-i", "sine=f=440:r=48000:d=30",
        "-frames:v", str(frames), "-shortest", "-pix_fmt", "yuv420p", str(path),
    )  # fmt: skip
    return path


def make_tone_clip(
    path: Path,
    *,
    frames: int,
    fps: tuple[int, int] = (30, 1),
    freq: int = 300,
    amplitude: str = "0.25",
    speech_seconds: int | None = None,
) -> Path:
    """Black video with a steady tone standing in for speech (silent after `speech_seconds`)."""
    num, den = fps
    gate = "" if speech_seconds is None else f"*lt(t,{speech_seconds})"
    _ffmpeg(
        "-f", "lavfi", "-i", f"color=c=black:s=160x120:r={num}/{den}:d={frames * den // num + 2}",
        "-f", "lavfi", "-i", f"aevalsrc='sin(2*PI*{freq}*t)*{amplitude}{gate}':s=48000:d={frames * den // num + 2}",
        "-frames:v", str(frames), "-shortest", "-pix_fmt", "yuv420p", "-c:a", "aac", str(path),
    )  # fmt: skip
    return path


def make_tone_wav(path: Path, *, freq: int, seconds: int, amplitude: str = "0.25") -> Path:
    """A steady mono 48 kHz tone, used as a stand-in for a music track."""
    _ffmpeg(
        "-f", "lavfi", "-i", f"aevalsrc='sin(2*PI*{freq}*t)*{amplitude}':s=48000:d={seconds}",
        "-c:a", "pcm_s16le", str(path),
    )  # fmt: skip
    return path
