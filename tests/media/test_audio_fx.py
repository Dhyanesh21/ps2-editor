"""Bleep and mute (M2): the sound under a word's output frames is replaced or silenced.

The spans in the Timeline are built by hand here: replay() does not emit audio effects yet
(docs/HANDOFF.md), so these tests prove the render half only.
"""

from array import array
from fractions import Fraction
from pathlib import Path

import pytest

from app.engine.models import AudioEffect, OutSpan, WordAnchor
from app.media.audio_fx import (
    BLEEP_HZ,
    RAMP,
    bleep_source,
    effect_spans,
    expr_seconds,
    mute_filters,
)
from app.media.render import render
from tests.fixtures import media
from tests.fixtures.audio import SR, decode_mono, tone_db
from tests.fixtures.timelines import plain_timeline

SPEECH_HZ = 440
FRAMES = 180  # 6 s


def _effect(kind: str, spans: list[tuple[int, int]], effect_id: str = "fx_0001") -> AudioEffect:
    return AudioEffect(
        effect_id=effect_id,
        group_id="g_0001",
        kind=kind,  # type: ignore[arg-type]
        anchor=WordAnchor(first_word="w_0001", last_word="w_0001"),
        out_spans=[OutSpan(out_in_frame=a, out_out_frame=b) for a, b in spans],
    )


@pytest.fixture(scope="module")
def speech_clips(clip_dir: Path) -> dict[tuple[int, int], Path]:
    return {
        fps: media.make_tone_clip(
            clip_dir / f"speech_{fps[0]}.mp4", frames=FRAMES, fps=fps, freq=SPEECH_HZ
        )
        for fps in ((30, 1), (30000, 1001))
    }


def _render(
    clip_dir: Path, clip: Path, name: str, effects: list[AudioEffect], fps: tuple[int, int]
) -> array:  # type: ignore[type-arg]
    out = clip_dir / f"{name}.mp4"
    render(plain_timeline(FRAMES, fps, audio_effects=effects), clip, out)
    return decode_mono(out)


def _edge_seconds(samples: array, freq: int, *, loud: bool, after: float) -> float:  # type: ignore[type-arg]
    """First 5 ms window after `after` where `freq` is present (loud) or gone (not loud)."""
    step = SR // 200
    t = int(after * SR)
    while t + step < len(samples):
        present = tone_db(samples, freq, t / SR, (t + step) / SR) > -30
        if present == loud:
            return t / SR
        t += step
    raise AssertionError("no edge found")


# ---------- small pure pieces ----------
def test_a_frame_in_an_ffmpeg_expression_is_an_exact_ratio_not_a_float() -> None:
    assert expr_seconds(30, Fraction(30000, 1001)) == "(30*1001/30000)"
    assert expr_seconds(0, Fraction(30, 1)) == "(0*1/30)"


def test_empty_spans_are_dropped_and_kinds_are_kept_apart() -> None:
    timeline = plain_timeline(
        FRAMES,
        audio_effects=[
            _effect("mute", [(10, 20)], "fx_0001"),
            _effect("bleep", [(30, 40), (50, 60)], "fx_0002"),
            _effect("bleep", [], "fx_0003"),  # its words were cut
        ],
    )
    mutes, bleeps = effect_spans(timeline)
    assert mutes == [(10, 20)]
    assert bleeps == [(30, 40), (50, 60)]


def test_mute_filters_ramp_over_five_milliseconds_inside_the_span() -> None:
    assert RAMP == Fraction(5, 1000)
    (text,) = mute_filters([(60, 90)], Fraction(30))
    assert "(60*1/30)" in text and "(90*1/30)" in text
    assert "(1/200)" in text  # the 5 ms ramp, as an exact ratio
    assert text.startswith("volume=")


def test_bleep_source_is_a_one_kilohertz_tone_gated_to_the_spans() -> None:
    assert BLEEP_HZ == 1000
    text = bleep_source([(60, 90)], Fraction(30), 6)
    assert text is not None and "1000" in text and "(60*1/30)" in text
    assert bleep_source([], Fraction(30), 6) is None


# ---------- rendered ----------
def test_mute_span_is_silent_and_the_rest_is_untouched(
    clip_dir: Path, speech_clips: dict[tuple[int, int], Path]
) -> None:
    clip = speech_clips[(30, 1)]
    base = _render(clip_dir, clip, "mute_base", [], (30, 1))
    muted = _render(clip_dir, clip, "mute_on", [_effect("mute", [(60, 90)])], (30, 1))
    assert tone_db(muted, SPEECH_HZ, 2.05, 2.95) < -60  # silent inside (after the 5 ms ramps)
    for t0, t1 in ((0.5, 1.9), (3.15, 5.5)):  # 2 frames of margin for the 10 ms audio fades
        assert abs(tone_db(muted, SPEECH_HZ, t0, t1) - tone_db(base, SPEECH_HZ, t0, t1)) < 0.5


@pytest.mark.parametrize("fps", [(30, 1), (30000, 1001)], ids=["30", "29.97"])
def test_mute_starts_and_ends_within_one_frame_of_its_span(
    clip_dir: Path, speech_clips: dict[tuple[int, int], Path], fps: tuple[int, int]
) -> None:
    frame_s = fps[1] / fps[0]
    muted = _render(
        clip_dir, speech_clips[fps], f"mute_edges_{fps[0]}", [_effect("mute", [(60, 90)])], fps
    )
    start = _edge_seconds(muted, SPEECH_HZ, loud=False, after=1.5)
    end = _edge_seconds(muted, SPEECH_HZ, loud=True, after=start + 0.1)
    assert abs(start - 60 * frame_s) <= frame_s
    assert abs(end - 90 * frame_s) <= frame_s


@pytest.mark.parametrize("fps", [(30, 1), (30000, 1001)], ids=["30", "29.97"])
def test_bleep_lands_on_its_out_span_within_one_frame_and_replaces_the_speech(
    clip_dir: Path, speech_clips: dict[tuple[int, int], Path], fps: tuple[int, int]
) -> None:
    frame_s = fps[1] / fps[0]
    out = _render(
        clip_dir, speech_clips[fps], f"bleep_{fps[0]}", [_effect("bleep", [(60, 90)])], fps
    )
    assert tone_db(out, BLEEP_HZ, 2.1 + 0.002, 2.9) > -20  # the 1 kHz tone is there
    assert tone_db(out, SPEECH_HZ, 2.1, 2.9) < -50  # the speech under it is gone
    assert tone_db(out, SPEECH_HZ, 0.5, 1.8) > -20  # speech outside is kept
    assert tone_db(out, BLEEP_HZ, 0.5, 1.8) < -50  # and no tone leaks outside
    start = _edge_seconds(out, BLEEP_HZ, loud=True, after=1.5)
    end = _edge_seconds(out, BLEEP_HZ, loud=False, after=start + 0.1)
    assert abs(start - 60 * frame_s) <= frame_s
    assert abs(end - 90 * frame_s) <= frame_s


def test_a_bleep_whose_words_were_cut_changes_nothing(
    clip_dir: Path, speech_clips: dict[tuple[int, int], Path]
) -> None:
    clip = speech_clips[(30, 1)]
    base = _render(clip_dir, clip, "empty_base", [], (30, 1))
    out = _render(clip_dir, clip, "empty_bleep", [_effect("bleep", [])], (30, 1))
    assert tone_db(out, BLEEP_HZ, 0.5, 5.5) < -50
    assert abs(tone_db(out, SPEECH_HZ, 0.5, 5.5) - tone_db(base, SPEECH_HZ, 0.5, 5.5)) < 0.5


def test_two_spans_of_one_effect_are_both_applied(
    clip_dir: Path, speech_clips: dict[tuple[int, int], Path]
) -> None:
    out = _render(
        clip_dir,
        speech_clips[(30, 1)],
        "bleep_two",
        [_effect("bleep", [(30, 60), (120, 150)])],
        (30, 1),
    )
    assert tone_db(out, BLEEP_HZ, 1.1, 1.9) > -20
    assert tone_db(out, BLEEP_HZ, 4.1, 4.9) > -20
    assert tone_db(out, BLEEP_HZ, 2.5, 3.5) < -50
