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


# ---------------- O1a: a time-cut edge inside a word moves to the quiet point (<= 150 ms) ----------------
# fake transcript words: w08 is 10.5-11.5 s, w14 is 19.5-20.5 s, a 500 ms gap before each
def resolve_one(intent: Intent, history=None) -> list:  # type: ignore[no-untyped-def,type-arg]
    history = history if history is not None else history_of()
    result = resolve_intent(
        intent,
        instruction="cut",
        part_index=0,
        timeline=timeline_of(history, Fraction(30)),
        view=VIEW,
        history=history,
        parse_time=parse,
    )
    assert isinstance(result, list)
    return result


def test_an_edge_100_ms_inside_a_word_moves_to_the_gap_and_says_so() -> None:
    (op,) = resolve_cuts("from 0:10.6 to 0:20", Fraction(30))
    assert op.src_ms == (10_500, 20_000)  # back to the start of w08: the whole word goes
    assert op.why.snapped_ms == 100
    assert op.why.decided_by == "rule:quiet_snap"


def test_the_end_edge_snaps_too() -> None:
    (op,) = resolve_cuts("from 0:10 to 0:20.4", Fraction(30))
    assert op.src_ms == (10_000, 20_500)  # w14 ends at 20.5 s: the whole word goes
    assert op.why.snapped_ms == 100


def test_exactly_150_ms_still_moves() -> None:
    (op,) = resolve_cuts("from 0:10.65 to 0:20", Fraction(30))
    assert op.src_ms[0] == 10_500
    assert op.why.snapped_ms == 150


def test_an_edge_200_ms_inside_a_word_stays() -> None:
    (op,) = resolve_cuts("from 0:10.7 to 0:20", Fraction(30))
    assert op.src_ms == (10_700, 20_000)  # too far from either end of w08: no quiet point near
    assert op.why.decided_by is None


def test_an_edge_already_in_a_gap_stays() -> None:
    (op,) = resolve_cuts("from 0:10.2 to 0:20", Fraction(30))
    assert op.src_ms == (10_200, 20_000)
    assert op.why.snapped_ms is None


def test_the_snap_is_worked_out_in_original_time_after_an_earlier_cut() -> None:
    history = history_of([cut(0, 5_000)])
    (op,) = resolve_cuts(
        "from 0:05.6 to 0:15", Fraction(30), history
    )  # current 5.6 = original 10.6
    assert op.src_ms == (10_500, 20_000)


def test_keep_only_moves_the_same_edge() -> None:
    ops = resolve_one(Intent(op="keep_only", target=TimeTarget(time_text="from 0:10.6 to 0:20")))
    assert [op.src_ms for op in ops] == [(0, 10_500), (20_000, 60_000)]


def test_speed_edges_never_quiet_snap() -> None:
    (op,) = resolve_one(
        Intent(op="speed", target=TimeTarget(time_text="from 0:10.6 to 0:20"), factor=2)
    )
    assert op.src_ms == (10_600, 20_000)


def test_a_topic_cut_is_on_word_edges_already_and_never_quiet_snapped() -> None:
    (op,) = resolve_one(Intent(op="cut", target=TopicTarget(query="cost")))
    assert op.src_ms == (30_000, 37_000)
    assert op.why.decided_by != "rule:quiet_snap"


def test_the_worked_example_30_s_edge_does_not_move() -> None:
    # Clip A (deepgram_long.json, 30 fps): 30.0 s falls inside 'advice' (29.79-30.11 s). Its end
    # is 110 ms away but touches 'at': no silence there, so it is not a quiet point. The gap
    # before 'advice' is 210 ms away, over 150. So 'Cut the first 30 seconds' stays where the
    # frame snap puts it and the worked example keeps its phase 6 hash d17facb0.
    from app.engine.history import History
    from app.engine.models import Rational, Source
    from tests.fixtures.real_views import view_from_deepgram

    view = view_from_deepgram("deepgram_long.json")
    clip_a = Source(
        source_id="src_clip_a",
        sha256="cd" * 32,
        duration_ms=222_810,
        fps=Rational(num=30, den=1),
        width=1920,
        height=1080,
        has_audio=True,
        vfr_normalised=False,
    )
    words = {w.word_id: (w.start_ms, w.end_ms) for w in view.words}
    timeline = replay(clip_a, view.sha256, words, [w.word_id for w in view.words], [])
    result = resolve_intent(
        Intent(op="cut", target=TimeTarget(time_text="the first 30 seconds")),
        instruction="Cut the first 30 seconds",
        part_index=0,
        timeline=timeline,
        view=view,
        history=History(),
        parse_time=parse,
    )
    assert isinstance(result, list)
    (op,) = result
    assert op.src_ms == (0, 30_000)
    assert op.why.snapped_ms is None and op.why.decided_by is None
