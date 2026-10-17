"""Replay properties (M4): rules that must hold for ANY cuts, speeds and fps, not just examples.

derandomize=True makes every run try the same inputs, so a failure here is reproducible;
database=None keeps Hypothesis from writing a .hypothesis/ folder.
"""

import math
from fractions import Fraction

from hypothesis import given, settings
from hypothesis import strategies as st

from app.engine.hashing import timeline_hash
from app.engine.models import EditGroup, OpCut, OpSpeed, Provenance, Rational, Source
from app.engine.replay import replay
from tests.fixtures.schema import assert_valid_timeline

PROPERTY = settings(derandomize=True, deadline=None, database=None, max_examples=300)
WHY = Provenance(instruction="property")
FPS = [(24, 1), (25, 1), (30, 1), (60, 1), (24_000, 1001), (30_000, 1001)]
SPEEDS = [(1, 4), (1, 2), (1, 1), (3, 2), (2, 1), (3, 1), (4, 1)]  # 0.25x to 4x, the allowed range
HALF = Fraction(1, 2)


@st.composite
def scenarios(draw: st.DrawFn) -> tuple[Source, list[EditGroup]]:
    """A source of 2-60 s at a random fps, and up to 8 groups of one cut or speed op each."""
    num, den = draw(st.sampled_from(FPS))
    duration = draw(st.integers(2_000, 60_000))
    source = Source(
        source_id="src_prop",
        sha256="b" * 64,
        duration_ms=duration,
        fps=Rational(num=num, den=den),
        width=1920,
        height=1080,
        has_audio=True,
        vfr_normalised=False,
    )
    groups: list[EditGroup] = []
    for seq in range(1, draw(st.integers(0, 8)) + 1):
        start = draw(st.integers(0, duration - 1))
        end = draw(st.integers(start + 1, duration))
        if draw(st.booleans()):
            op: OpCut | OpSpeed = OpCut(src_ms=(start, end), why=WHY)
        else:
            sp_num, sp_den = draw(st.sampled_from(SPEEDS))
            op = OpSpeed(src_ms=(start, end), num=sp_num, den=sp_den, why=WHY)
        groups.append(
            EditGroup(
                group_id=f"g_{seq:04d}",
                seq=seq,
                instruction="x",
                enabled=draw(st.booleans()),
                ops=[op],
            )
        )
    return source, groups


def _half_up(x: Fraction) -> int:
    return math.floor(x + HALF)


@PROPERTY
@given(scenarios())
def test_output_length_is_the_sum_of_segment_durations_over_speed(
    scenario: tuple[Source, list[EditGroup]],
) -> None:
    source, groups = scenario
    timeline = replay(source, "a" * 64, {}, [], groups)
    fps = Fraction(source.fps.num, source.fps.den)
    segments = timeline.segments

    exact = Fraction(0)
    for seg in segments:
        # each edge is the original ms rounded half up ONCE, computed here with Fractions
        assert seg.src_in_frame == _half_up(Fraction(seg.src_in_ms) * fps / 1000)
        assert seg.src_out_frame == _half_up(Fraction(seg.src_out_ms) * fps / 1000)
        speed = Fraction(seg.speed.num, seg.speed.den)
        exact_length = Fraction(seg.src_out_frame - seg.src_in_frame) / speed
        assert seg.out_out_frame - seg.out_in_frame == _half_up(exact_length)
        exact += exact_length

    assert [s.out_in_frame for s in segments] == [0, *[s.out_out_frame for s in segments]][
        : len(segments)
    ]  # contiguous from 0
    total = segments[-1].out_out_frame if segments else 0
    assert timeline.duration.out_frames == total
    assert abs(total - exact) <= Fraction(len(segments), 2)  # one rounding per segment, no drift
    assert timeline.duration.ms == _half_up(Fraction(total) * 1000 / fps)
    assert_valid_timeline(timeline)


@PROPERTY
@given(st.data())
def test_replay_is_deterministic(data: st.DataObject) -> None:
    source, groups = data.draw(scenarios())
    shuffled = data.draw(st.permutations(groups))  # replay sorts by seq, so input order is moot
    round_trip = [EditGroup.model_validate_json(g.model_dump_json()) for g in groups]
    hashes = {
        timeline_hash(replay(source, "a" * 64, {}, [], variant))
        for variant in (groups, groups, shuffled, round_trip)
    }
    assert len(hashes) == 1
