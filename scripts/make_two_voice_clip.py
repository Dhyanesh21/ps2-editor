"""Make samples/two_voice_synthetic.mp4 from samples/two_voice_script.txt (a SYNTHETIC test clip).

    .venv/bin/python scripts/make_two_voice_clip.py [--seed N]

Needs the optional `samples` extra (`uv pip install --python .venv/bin/python -e '.[samples]'`)
and the two Kokoro files in samples/tts/ (see SOURCES.md); their sha256 is checked before use.

Offline TTS (Kokoro-82M through kokoro-onnx), two voices: HOST am_michael, GUEST bf_emma.
Directives in the script:
  [SILENCE n]              the next line starts n s after the previous one ends (instead of 0.4 s)
  [OVERLAP n]              the next line starts n s before the previous one ends; both are heard
  [BACKCHANNEL at n] X: t  line t by X mixed into the line above, n s after it starts; the line
                           after it still follows the line above
Background music is app/media/music.py's seeded generator at a constant level 20 dB under the
speech (no ducking). The video is one plain colour at a constant 30 fps, exactly as long as the
audio. All timing is integer samples at 48 kHz, so the same script and seed give the same file.

Also writes <out>.truth.json: every line's speaker, text and original start/end in ms.
"""

import argparse
import hashlib
import json
import math
import re
import subprocess
import sys
import tempfile
import wave
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.media.music import SAMPLE_RATE, music_loop

DEFAULT_SEED = 2026
FPS = 30
SAMPLES_PER_FRAME = SAMPLE_RATE // FPS  # 1600: a whole number, so frames and samples line up
GAP_MS = 400
LEAD_IN_MS = 500
TAIL_MS = 1000
MUSIC_UNDER_SPEECH_DB = 20
PEAK_LIMIT = 0.98
BACKGROUND = "0x1e2a38"
SIZE = "1280x720"

VOICES = {"HOST": ("am_michael", "en-us"), "GUEST": ("bf_emma", "en-gb")}
MODEL_FILES = {
    "kokoro-v1.0.onnx": "7d5df8ecf7d4b1878015a32686053fd0eebe2bc377234608764cc0ef3636a6c5",
    "voices-v1.0.bin": "bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d",
}

_SPEAKERS = "|".join(VOICES)
_NUMBER = r"(\d+(?:\.\d+)?)"
_LINE = re.compile(rf"^({_SPEAKERS}):\s*(.+)$")
_SILENCE = re.compile(rf"^\[SILENCE {_NUMBER}\]$")
_OVERLAP = re.compile(rf"^\[OVERLAP {_NUMBER}\]$")
_BACKCHANNEL = re.compile(rf"^\[BACKCHANNEL at {_NUMBER}\]\s*({_SPEAKERS}):\s*(.+)$")


@dataclass(frozen=True)
class Line:
    speaker: str
    text: str
    gap_ms: int  # from the previous line's end to this line's start; negative = overlap
    backchannel_at_ms: int | None = None  # set: mixed into the line above, this far in


@dataclass(frozen=True)
class Placed:
    line: Line
    start: int  # samples at SAMPLE_RATE
    end: int


def _ms(seconds: str) -> int:
    return int(Decimal(seconds) * 1000)


def parse_script(text: str) -> list[Line]:
    """Script text -> lines in order. Unknown lines or a directive with no line after it raise."""
    lines: list[Line] = []
    gap: int | None = None
    for number, raw in enumerate(text.splitlines(), 1):
        row = raw.strip()
        if not row or row.startswith("#"):
            continue
        if m := _SILENCE.match(row) or _OVERLAP.match(row):
            if gap is not None:
                raise ValueError(f"line {number}: two timing directives in a row")
            gap = _ms(m[1]) if m.re is _SILENCE else -_ms(m[1])
        elif m := _BACKCHANNEL.match(row):
            if not lines or lines[-1].backchannel_at_ms is not None:
                raise ValueError(f"line {number}: a backchannel needs a normal line above it")
            lines.append(Line(m[2], m[3], 0, _ms(m[1])))
        elif m := _LINE.match(row):
            lines.append(Line(m[1], m[2], GAP_MS if gap is None else gap))
            gap = None
        else:
            raise ValueError(f"line {number}: not a speaker line or a known directive: {row!r}")
    if gap is not None:
        raise ValueError("the script ends with a timing directive and no line after it")
    return lines


def layout(lines: list[Line], lengths: list[int]) -> tuple[list[Placed], int]:
    """Where each line starts, in samples; and the total length (whole 30 fps frames)."""
    per_ms = SAMPLE_RATE // 1000
    placed: list[Placed] = []
    parent: Placed | None = None
    # the latest end of any normal line so far (or the lead-in): a short line that overlaps a long
    # one ends inside it, and the next line must follow the long one, not the short one
    cursor = LEAD_IN_MS * per_ms
    for line, length in zip(lines, lengths, strict=True):
        if line.backchannel_at_ms is not None:
            assert parent is not None
            start = parent.start + line.backchannel_at_ms * per_ms
            if start + length > parent.end:
                raise ValueError(f"backchannel {line.text!r} runs past the end of the line above")
            placed.append(Placed(line, start, start + length))
            continue
        start = cursor + line.gap_ms * per_ms if placed else cursor
        if parent is not None and start <= parent.start:
            raise ValueError(f"overlap before {line.text!r} is longer than the line above")
        parent = Placed(line, start, start + length)
        placed.append(parent)
        cursor = max(cursor, parent.end)
    end = max(p.end for p in placed) + TAIL_MS * per_ms
    total = -(-end // SAMPLES_PER_FRAME) * SAMPLES_PER_FRAME
    return placed, total


def _rms(x: np.ndarray) -> float:
    return math.sqrt(float(np.mean(np.square(x))))


def mix(
    placed: list[Placed], clips: list[np.ndarray], total: int, seed: int
) -> tuple[bytes, float]:
    """16-bit mono PCM of speech plus music; and the measured music level against speech (dB)."""
    speech = np.zeros(total)
    spoken = np.zeros(total, dtype=bool)
    for p, clip in zip(placed, clips, strict=True):
        speech[p.start : p.end] += clip  # summed, so overlapping lines are both heard
        spoken[p.start : p.end] = True

    loop = np.frombuffer(music_loop(seed), dtype="<i2").astype(np.float64) / 32767
    music = np.tile(loop, -(-total // len(loop)))[:total]
    speech_rms = _rms(speech[spoken])
    music *= speech_rms * 10 ** (-MUSIC_UNDER_SPEECH_DB / 20) / _rms(music)

    out = speech + music
    peak = float(np.max(np.abs(out)))
    if peak > PEAK_LIMIT:
        out *= PEAK_LIMIT / peak  # once, for the whole mix, so the level gap is kept
    level_db = 20 * math.log10(_rms(music) / speech_rms)
    # half up by floor(x + 1/2), as in app/media/music.py; never round()
    ints = np.clip(np.floor(out * 32767 + 0.5), -32767, 32767).astype("<i2")
    return ints.tobytes(), level_db


def check_models(models: Path) -> None:
    for name, digest in MODEL_FILES.items():
        path = models / name
        if not path.exists():
            sys.exit(f"{path} is missing: download it as SOURCES.md says")
        if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            sys.exit(f"{path} is not the pinned file (sha256 differs); refusing to use it")


def synthesize(lines: list[Line], models: Path) -> list[np.ndarray]:
    """Each line as 48 kHz mono float. Kokoro makes 24 kHz; ffmpeg resamples it."""
    from kokoro_onnx import Kokoro  # optional extra, only needed here

    kokoro = Kokoro(str(models / "kokoro-v1.0.onnx"), str(models / "voices-v1.0.bin"))
    clips = []
    for line in lines:
        voice, lang = VOICES[line.speaker]
        audio, rate = kokoro.create(line.text, voice=voice, speed=1.0, lang=lang)
        resampled = subprocess.run(
            ["ffmpeg", "-v", "error", "-f", "f32le", "-ar", str(rate), "-ac", "1", "-i", "pipe:0",
             "-af", f"aresample={SAMPLE_RATE}", "-f", "f32le", "pipe:1"],
            input=audio.astype("<f4").tobytes(), capture_output=True, check=True,
        ).stdout  # fmt: skip
        clips.append(np.frombuffer(resampled, dtype="<f4").astype(np.float64))
    return clips


def write_wav(path: Path, pcm: bytes) -> None:
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(SAMPLE_RATE)
        out.writeframes(pcm)


def encode(wav: Path, frames: int, out: Path) -> None:
    """One plain colour at a constant 30 fps for `frames` frames, with the WAV as AAC.
    Single-threaded and bitexact, with no metadata, so the bytes repeat."""
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y",
         "-f", "lavfi", "-i", f"color=c={BACKGROUND}:s={SIZE}:r={FPS}", "-i", str(wav),
         "-frames:v", str(frames), "-r", str(FPS), "-fps_mode", "cfr",
         "-c:v", "libx264", "-preset", "medium", "-tune", "stillimage", "-pix_fmt", "yuv420p",
         "-threads", "1", "-c:a", "aac", "-b:a", "160k", "-ar", str(SAMPLE_RATE),
         "-map_metadata", "-1", "-fflags", "+bitexact", "-flags:v", "+bitexact",
         "-flags:a", "+bitexact", "-movflags", "+faststart", str(out)],
        check=True,
    )  # fmt: skip


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument("--script", type=Path, default=ROOT / "samples" / "two_voice_script.txt")
    parser.add_argument("--out", type=Path, default=ROOT / "samples" / "two_voice_synthetic.mp4")
    parser.add_argument("--models", type=Path, default=ROOT / "samples" / "tts")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED, help="music seed")
    args = parser.parse_args()

    lines = parse_script(args.script.read_text())
    check_models(args.models)
    clips = synthesize(lines, args.models)
    placed, total = layout(lines, [len(c) for c in clips])
    pcm, level_db = mix(placed, clips, total, args.seed)

    with tempfile.TemporaryDirectory() as tmp:
        wav = Path(tmp) / "mix.wav"
        write_wav(wav, pcm)
        encode(wav, total // SAMPLES_PER_FRAME, args.out)

    per_ms = SAMPLE_RATE // 1000
    truth = {
        "script": args.script.name,
        "music_seed": args.seed,
        "voices": {speaker: voice for speaker, (voice, _) in VOICES.items()},
        "duration_ms": total // per_ms,
        "lines": [
            {
                "speaker": p.line.speaker,
                "text": p.line.text,
                "start_ms": p.start // per_ms,
                "end_ms": p.end // per_ms,
                "backchannel": p.line.backchannel_at_ms is not None,
            }
            for p in placed
        ],
    }
    truth_path = args.out.with_suffix(".truth.json")
    truth_path.write_text(json.dumps(truth, indent=2, ensure_ascii=False) + "\n")

    digest = hashlib.sha256(args.out.read_bytes()).hexdigest()
    print(f"lines: {len(placed)}, length: {total} samples = {total // SAMPLES_PER_FRAME} frames "
          f"at {FPS} fps = {total / SAMPLE_RATE:.3f} s")  # fmt: skip
    print(f"music level against speech: {level_db:.2f} dB (seed {args.seed})")
    print(f"wrote {args.out}\n  sha256 {digest}\nwrote {truth_path}")


if __name__ == "__main__":
    main()
