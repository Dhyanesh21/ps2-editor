"""Frame snapping: every cut edge the resolver emits lands on a frame boundary (replay's TODO 3.3).

Replay turns ms into frames with one half-up rounding per edge. If the resolver stores ms that
already sit on a frame, the two agree, no sub-frame sliver is left, and pieces that touch in the
original share the exact same edge.
"""

import itertools
from fractions import Fraction

import pytest
from hypothesis import given
from hypothesis import strategies as st

from app.engine.history import add_group
from app.engine.models import Intent, OpCut, TimeTarget, TopicTarget
from app.engine.replay import replay
from app.engine.resolver import resolve_intent, snap_ms
from app.engine.timemap import frame_to_ms, ms_to_frame
from app.engine.validator import LanguageError
from app.parser.timeexpr import parse
from tests.fixtures.fake_transcript import (
    VIEW,
    cut,
    history_of,
    source,
    speed,
    timeline_of,
)

NTSC = Fraction(30000, 1001)
FPS = [Fraction(24), Fraction(25), NTSC, Fraction(60)]


def resolve_cuts(text: str, fps: Fraction, history=None, instruction: str = "cut") -> list[OpCut]:  # type: ignore[no-untyped-def]
    history = history if history is not None else history_of()
    result = resolve_intent(
        Intent(op="cut", target=TimeTarget(time_text=text)),
        instruction=instruction,
        part_index=0,
        timeline=timeline_of(history, fps),
        view=VIEW,
        history=history,
        parse_time=parse,
    )
    assert isinstance(result, list)
    cuts = [op for op in result if isinstance(op, OpCut)]
    assert len(cuts) == len(result)
    return cuts


# ---------------- ms_to_frame (promoted from replay) ----------------
@pytest.mark.parametrize(
    ("ms", "fps", "frame"),
    [
        (0, Fraction(30), 0),
        (500, Fraction(30), 15),
        (16, Fraction(30), 0),  # 0.48 of a frame
        (17, Fraction(30), 1),  # 0.51 of a frame: half up
        (10_000, NTSC, 300),  # 299.7
        (20_000, NTSC, 599),  # 599.4
    ],
)
def test_ms_to_frame_rounds_half_up(ms: int, fps: Fraction, frame: int) -> None:
    assert ms_to_frame(ms, fps) == frame


# ---------------- snap_ms ----------------
@pytest.mark.parametrize(
    ("ms", "fps", "want"),
    [(500, Fraction(30), 500), (10_000, NTSC, 10_010), (20_000, NTSC, 19_987), (0, NTSC, 0)],
)
def test_snap_examples(ms: int, fps: Fraction, want: int) -> None:
    assert snap_ms(ms, fps) == want


@given(ms=st.integers(min_value=0, max_value=10_000_000), fps=st.sampled_from(FPS))
def test_snapping_keeps_the_frame_is_idempotent_and_moves_less_than_a_frame(
    ms: int, fps: Fraction
) -> None:
    snapped = snap_ms(ms, fps)
    assert ms_to_frame(snapped, fps) == ms_to_frame(ms, fps)  # replay sees the same frame
    assert snap_ms(snapped, fps) == snapped
    assert snapped == frame_to_ms(ms_to_frame(ms, fps), fps)  # it IS a frame boundary
    assert abs(snapped - ms) <= 21  # half a frame at the slowest rate (24 fps)


# ---------------- resolver output ----------------
def test_edges_are_snapped_and_the_shift_is_recorded() -> None:
    (op,) = resolve_cuts("from 0:10 to 0:20", NTSC)
    assert op.src_ms == (10_010, 19_987)
    assert op.why.snapped_ms == 13  # the larger of the two moves (10 ms and 13 ms)


def test_a_range_shorter_than_a_frame_is_nothing_to_target() -> None:
    with pytest.raises(LanguageError) as error:
        resolve_cuts("from 0:10.000 to 0:10.010", Fraction(30))  # 10 ms, a third of a frame
    assert error.value.code == "NOTHING_TO_TARGET"


def test_pieces_that_touch_share_the_same_snapped_edge() -> None:
    history = history_of([speed(20_000, 30_000, 2)])
    pieces = resolve_cuts("from 0:15 to 0:30", NTSC, history)
    assert len(pieces) == 3
    for left, right in itertools.pairwise(pieces):
        assert left.src_ms[1] == right.src_ms[0]  # no gap, no overlap


@pytest.mark.parametrize("fps", FPS, ids=[str(f) for f in FPS])
def test_resolver_cuts_never_leave_a_sub_frame_sliver(fps: Fraction) -> None:
    history = history_of([speed(20_000, 30_000, 2)])
    timeline_before = timeline_of(history, fps)
    pieces = resolve_cuts("from 0:12.345 to 0:31.789", fps, history)
    after = add_group(history, "cut", pieces)
    timeline = timeline_of(after, fps)
    assert timeline.warnings == []  # no SUB_FRAME_SEGMENT_DROPPED
    assert timeline.duration.out_frames < timeline_before.duration.out_frames


def test_word_cuts_are_snapped_too() -> None:
    history = history_of()
    result = resolve_intent(
        Intent(op="cut", target=TopicTarget(query="pricing")),
        instruction="cut the part about pricing",
        part_index=0,
        timeline=timeline_of(history, NTSC),
        view=VIEW,
        history=history,
        parse_time=parse,
        choice="o_w_0016_w_0020",
    )
    assert isinstance(result, list)
    (op,) = result
    assert isinstance(op, OpCut)
    # 22500 ms is frame 674.325 -> 674 -> 22489 ms; 29500 ms is frame 884.1 -> 884 -> 29496 ms
    assert op.src_ms == (frame_to_ms(674, NTSC), frame_to_ms(884, NTSC))
    assert ms_to_frame(op.src_ms[0], NTSC) == 674


def test_replay_and_resolver_agree_on_the_removed_frames() -> None:
    before = timeline_of(history_of(), NTSC)
    pieces = resolve_cuts("from 0:10 to 0:20", NTSC)
    after = timeline_of(add_group(history_of(), "cut", pieces), NTSC)
    removed = before.duration.out_frames - after.duration.out_frames
    assert removed == ms_to_frame(20_000, NTSC) - ms_to_frame(10_000, NTSC)  # 599 - 300
    assert source(NTSC).fps.num == 30000  # the fixture really is 29.97


def test_cut_helper_is_a_plain_cut() -> None:
    assert replay is not None and cut(0, 1).src_ms == (0, 1)  # keeps the fixture imports honest


def test_the_last_frame_may_end_a_few_ms_before_the_round_number() -> None:
    # 60 s at 29.97 fps is 1798 frames = 59 993 ms, so "to 1:00" is 7 ms past the end
    assert source(NTSC).duration_ms == 60_000
    assert timeline_of(history_of(), NTSC).duration.ms == 59_993
    (op,) = resolve_cuts("from 0:50 to 1:00", NTSC)
    assert op.src_ms[1] == snap_ms(59_993, NTSC)


def test_but_a_full_second_past_the_end_is_still_out_of_range() -> None:
    with pytest.raises(LanguageError) as error:
        resolve_cuts("from 0:50 to 1:01", NTSC)
    assert error.value.code == "OUT_OF_RANGE"
