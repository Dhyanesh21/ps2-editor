"""Bleep and mute (M2): spans built by replay() from word anchors, then rendered.

test_audio_fx.py builds its spans by hand. Here the Timeline comes from replay(), after a cut
and a 2x speed edit have moved the word, so the sound has to follow the word and not the clock.
"""

from array import array
from fractions import Fraction
from pathlib import Path

import pytest

from app.engine.models import (
    Anchor,
    EditGroup,
    OpCut,
    Operation,
    OpMute,
    OpSpeed,
    Provenance,
    Rational,
    Source,
    Timeline,
)
from app.engine.replay import replay
from app.media.audio_fx import BLEEP_HZ
from app.media.render import render
from tests.fixtures import media
from tests.fixtures.audio import SR, decode_mono, tone_db

SPEECH_HZ = 440
WHY = Provenance(instruction="test")
FRAMES = 360  # 12 s at 30 fps, six 2-second words
WORDS = {f"w_{n:04d}": ((n - 1) * 2000, n * 2000) for n in range(1, 7)}


def _timeline(fps: tuple[int, int], *ops: Operation) -> Timeline:
    source = Source(
        source_id="src_test",
        sha256="b" * 64,
        duration_ms=FRAMES * 1000 * fps[1] // fps[0],
        fps=Rational(num=fps[0], den=fps[1]),
        width=160,
        height=120,
        has_audio=True,
        vfr_normalised=False,
    )
    groups = [
        EditGroup(group_id=f"g_{n:04d}", seq=n, instruction=f"step {n}", ops=[op])
        for n, op in enumerate(ops, start=1)
    ]
    return replay(source, "a" * 64, WORDS, list(WORDS), groups)


def _edge_seconds(samples: array, freq: int, *, loud: bool, after: float) -> float:  # type: ignore[type-arg]
    step = SR // 200
    t = int(after * SR)
    while t + step < len(samples):
        if (tone_db(samples, freq, t / SR, (t + step) / SR) > -30) == loud:
            return t / SR
        t += step
    raise AssertionError("no edge found")


@pytest.mark.parametrize("fps", [(30, 1), (30000, 1001)], ids=["30", "29.97"])
def test_a_bleep_follows_its_word_through_a_cut_and_a_2x_edit(
    clip_dir: Path, fps: tuple[int, int]
) -> None:
    clip = media.make_tone_clip(
        clip_dir / f"fx_{fps[0]}.mp4", frames=FRAMES, fps=fps, freq=SPEECH_HZ
    )
    timeline = _timeline(
        fps,
        OpCut(src_ms=(0, 2000), why=WHY),  # w_0001 gone
        OpSpeed(src_ms=(4000, 8000), num=2, den=1, why=WHY),  # w_0003 and w_0004 at 2x
        OpMute(op="bleep", anchor=Anchor(first_word="w_0004", last_word="w_0004"), why=WHY),
    )
    # w_0002 fills output frames 0-60, w_0003 60-90, w_0004 90-120 (worked out by hand)
    assert [(s.out_in_frame, s.out_out_frame) for s in timeline.audio_effects[0].out_spans] == [
        (90, 120)
    ]
    out = clip_dir / f"fx_out_{fps[0]}.mp4"
    render(timeline, clip, out)
    samples = decode_mono(out)

    frame_s = Fraction(fps[1], fps[0])
    start = _edge_seconds(samples, BLEEP_HZ, loud=True, after=1.5)
    end = _edge_seconds(samples, BLEEP_HZ, loud=False, after=start + 0.1)
    assert abs(start - float(90 * frame_s)) <= float(frame_s)
    assert abs(end - float(120 * frame_s)) <= float(frame_s)
    assert tone_db(samples, SPEECH_HZ, 0.3, 2.8) > -20  # the words before it are untouched
    assert tone_db(samples, BLEEP_HZ, 0.3, 2.8) < -50


def test_a_bleep_on_a_cut_word_renders_as_plain_speech(clip_dir: Path) -> None:
    clip = media.make_tone_clip(clip_dir / "fx_cut.mp4", frames=FRAMES, freq=SPEECH_HZ)
    timeline = _timeline(
        (30, 1),
        OpMute(op="bleep", anchor=Anchor(first_word="w_0004", last_word="w_0004"), why=WHY),
        OpCut(src_ms=(6000, 8000), why=WHY),
    )
    out = clip_dir / "fx_cut_out.mp4"
    render(timeline, clip, out)
    samples = decode_mono(out)
    assert tone_db(samples, BLEEP_HZ, 0.3, 9.5) < -50
