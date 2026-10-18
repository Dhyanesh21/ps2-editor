"""Render sync (M5): after cut + 2x speed + reorder every beep lands on its flash.

The clip has a white flash and a 1 kHz beep that start together every 30 frames. The Timeline
comes from the real `replay()`, so the frame numbers are the engine's, not ours.
"""

import subprocess
from array import array
from fractions import Fraction
from pathlib import Path

import pytest

from app.engine.models import (
    Anchor,
    EditGroup,
    OpCut,
    Operation,
    OpReorder,
    OpSpeed,
    Provenance,
    Rational,
    Source,
    Timeline,
)
from app.engine.replay import replay
from app.media.render import render
from tests.fixtures import media

WHY = Provenance(instruction="test")
SECONDS = 8
SAMPLE_RATE = 16_000
FPS_CASES = [(30000, 1001), (30, 1)]


def _words(frame_ms: int) -> dict[str, tuple[int, int]]:
    """Eight words, one per 30-frame block: w_0001 is the first block."""
    return {f"w_{i + 1:04d}": (i * frame_ms, (i + 1) * frame_ms) for i in range(SECONDS)}


def _timeline(fps: tuple[int, int]) -> Timeline:
    block_ms = 30 * 1000 * fps[1] // fps[0]  # 30 frames: 1001 ms at 29.97, 1000 ms at 30
    words = _words(block_ms)

    def group(seq: int, op: Operation) -> EditGroup:
        return EditGroup(group_id=f"g_{seq:04d}", seq=seq, instruction="x", ops=[op])

    groups = [
        group(1, OpCut(src_ms=words["w_0003"], why=WHY)),
        group(2, OpSpeed(src_ms=(words["w_0005"][0], words["w_0006"][1]), num=2, den=1, why=WHY)),
        group(
            3,
            OpReorder(
                block=Anchor(first_word="w_0008", last_word="w_0008"),
                after_word="w_0001",
                why=WHY,
            ),
        ),
    ]
    source = Source(
        source_id="src_test",
        sha256="b" * 64,
        duration_ms=SECONDS * block_ms,
        fps=Rational(num=fps[0], den=fps[1]),
        width=160,
        height=120,
        has_audio=True,
        vfr_normalised=False,
    )
    return replay(source, "a" * 64, words, list(words), groups)


def _decode(path: Path, *args: str, fmt: str) -> bytes:
    done = subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), *args, "-f", fmt, "-"],
        capture_output=True,
        check=True,
        timeout=120,
    )
    return done.stdout


def _flash_frames(path: Path) -> list[int]:
    """Output frame numbers where a white run starts."""
    raw = _decode(path, "-vf", "scale=4:4", "-pix_fmt", "gray", fmt="rawvideo")
    starts, was_white = [], False
    for n in range(len(raw) // 16):
        white = sum(raw[n * 16 : (n + 1) * 16]) / 16 > 128
        if white and not was_white:
            starts.append(n)
        was_white = white
    return starts


def _beep_seconds(path: Path) -> list[Fraction]:
    """Times (s) where a beep starts, from 1 ms energy windows.

    AAC rings for a few ms after a beep stops, so a new beep needs 20 quiet windows before it.
    """
    raw = _decode(path, "-vn", "-ac", "1", "-ar", str(SAMPLE_RATE), fmt="s16le")
    samples = array("h")
    samples.frombytes(raw)
    window = SAMPLE_RATE // 1000
    starts, quiet = [], 20  # start of the file counts as silence
    for i in range(0, len(samples) - window, window):
        loud = max(abs(s) for s in samples[i : i + window]) > 1500
        if loud and quiet >= 20:
            starts.append(Fraction(i, SAMPLE_RATE))
        quiet = 0 if loud else quiet + 1
    return starts


def _expected_flash_frames(timeline: Timeline) -> list[int]:
    """Where the source's flashes (every 30 frames) play, worked out from the segments alone."""
    found = []
    for seg in timeline.segments:
        first = -(-seg.src_in_frame // 30) * 30  # first flash frame at or after the segment start
        for frame in range(first, seg.src_out_frame, 30):
            offset = Fraction((frame - seg.src_in_frame) * seg.speed.den, seg.speed.num)
            found.append(seg.out_in_frame + int(offset + Fraction(1, 2)))
    return found


@pytest.fixture(scope="module", params=FPS_CASES, ids=["29.97", "30"])
def rendered(request: pytest.FixtureRequest, clip_dir: Path) -> tuple[Timeline, Path]:
    fps: tuple[int, int] = request.param
    name = f"{fps[0]}_{fps[1]}"
    clip = media.make_beep_flash_clip(clip_dir / f"beep_{name}.mp4", seconds=SECONDS, fps=fps)
    timeline = _timeline(fps)
    out = clip_dir / f"out_{name}.mp4"
    render(timeline, clip, out)
    return timeline, out


def test_the_timeline_used_here_really_has_a_cut_a_speed_up_and_a_reorder(
    rendered: tuple[Timeline, Path],
) -> None:
    timeline, _ = rendered
    speeds = {(s.speed.num, s.speed.den) for s in timeline.segments}
    assert (2, 1) in speeds
    assert timeline.segments[1].src_in_frame == 7 * 30  # w_0008 plays second, after w_0001
    assert 2 * 30 not in [s.src_in_frame for s in timeline.segments]  # w_0003 was cut


def test_beeps_land_on_flashes_after_cut_speed_reorder(rendered: tuple[Timeline, Path]) -> None:
    timeline, out = rendered
    fps = Fraction(timeline.source.fps.num, timeline.source.fps.den)
    flashes = _flash_frames(out)
    beeps = _beep_seconds(out)
    assert len(flashes) == len(beeps) == len(_expected_flash_frames(timeline))
    for flash_frame, beep_s in zip(flashes, beeps, strict=True):
        assert abs(beep_s * fps - flash_frame) <= 1  # within one frame


def test_every_flash_plays_where_the_timeline_says_it_should(
    rendered: tuple[Timeline, Path],
) -> None:
    timeline, out = rendered
    for got, want in zip(_flash_frames(out), _expected_flash_frames(timeline), strict=True):
        assert abs(got - want) <= 1


def test_output_frame_count_equals_timeline_duration(rendered: tuple[Timeline, Path]) -> None:
    timeline, out = rendered
    done = subprocess.run(
        ["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0",
         "-show_entries", "stream=nb_read_frames", "-of", "csv=p=0", str(out)],
        capture_output=True, text=True, check=True, timeout=60,
    )  # fmt: skip
    assert int(done.stdout.strip().rstrip(",")) == timeline.duration.out_frames


def test_audio_is_as_long_as_the_video_within_one_frame(rendered: tuple[Timeline, Path]) -> None:
    timeline, out = rendered
    fps = Fraction(timeline.source.fps.num, timeline.source.fps.den)
    raw = _decode(out, "-vn", "-ac", "1", "-ar", str(SAMPLE_RATE), fmt="s16le")
    audio_s = Fraction(len(raw) // 2, SAMPLE_RATE)
    assert abs(audio_s * fps - timeline.duration.out_frames) <= 1


def test_the_original_clip_is_not_modified(clip_dir: Path) -> None:
    clip = media.make_beep_flash_clip(clip_dir / "untouched.mp4", seconds=SECONDS)
    before = clip.read_bytes()
    render(_timeline((30000, 1001)), clip, clip_dir / "untouched_out.mp4")
    assert clip.read_bytes() == before


def test_a_clip_without_audio_renders_video_only(clip_dir: Path) -> None:
    clip = media.make_beep_flash_clip(clip_dir / "mute.mp4", seconds=SECONDS, with_audio=False)
    timeline = _timeline((30000, 1001)).model_copy(
        update={"source": _timeline((30000, 1001)).source.model_copy(update={"has_audio": False})}
    )
    out = clip_dir / "mute_out.mp4"
    render(timeline, clip, out)
    assert len(_flash_frames(out)) == len(_expected_flash_frames(timeline))
