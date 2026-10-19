"""Replay (M2, M4): cuts, speed, reorder and exact frame rounding.

Expected numbers are worked out by hand.
"""

import pytest

from app.engine.hashing import timeline_hash
from app.engine.models import (
    Anchor,
    EditGroup,
    OpCaption,
    OpCut,
    Operation,
    OpReorder,
    OpSpeed,
    OpStyle,
    Provenance,
    Rational,
    Segment,
    Source,
    Style,
    Timeline,
)
from app.engine.replay import ReplayError, replay
from tests.fixtures.schema import assert_valid_timeline

WHY = Provenance(instruction="test")
TRANSCRIPT_SHA = "a" * 64
WORDS = {
    "w_0001": (0, 1000),
    "w_0002": (1000, 2000),
    "w_0003": (2000, 3000),
    "w_0004": (3000, 4000),
}


def _source(duration_ms: int = 300_000, fps: tuple[int, int] = (30, 1)) -> Source:
    return Source(
        source_id="src_test",
        sha256="b" * 64,
        duration_ms=duration_ms,
        fps=Rational(num=fps[0], den=fps[1]),
        width=1920,
        height=1080,
        has_audio=True,
        vfr_normalised=False,
    )


def _group(seq: int, *ops: Operation, enabled: bool = True) -> EditGroup:
    return EditGroup(
        group_id=f"g_{seq:04d}", seq=seq, instruction=f"step {seq}", enabled=enabled, ops=list(ops)
    )


def _cut(start: int, end: int) -> OpCut:
    return OpCut(src_ms=(start, end), why=WHY)


def _speed(start: int, end: int, num: int, den: int = 1) -> OpSpeed:
    return OpSpeed(src_ms=(start, end), num=num, den=den, why=WHY)


def _run(groups: list[EditGroup], source: Source | None = None) -> list[Segment]:
    timeline = replay(source or _source(), TRANSCRIPT_SHA, WORDS, list(WORDS), groups)
    assert_valid_timeline(timeline)
    return timeline.segments


def _edges(segments: list[Segment]) -> list[tuple[int, int, int, int]]:
    """(src_in_ms, src_out_ms, out_in_frame, out_out_frame) per segment."""
    return [(s.src_in_ms, s.src_out_ms, s.out_in_frame, s.out_out_frame) for s in segments]


def test_no_groups_is_one_segment_of_the_whole_original() -> None:
    assert _edges(_run([])) == [(0, 300_000, 0, 9000)]


def test_one_cut_drops_the_range_and_output_starts_at_zero() -> None:
    segments = _run([_group(1, _cut(0, 30_000))])
    assert _edges(segments) == [(30_000, 300_000, 0, 8100)]
    assert segments[0].src_in_frame == 900


def test_two_cuts_leave_two_segments_with_summed_output_frames() -> None:
    segments = _run([_group(1, _cut(0, 30_000)), _group(2, _cut(160_000, 178_000))])
    assert _edges(segments) == [(30_000, 160_000, 0, 3900), (178_000, 300_000, 3900, 7560)]


def test_speed_2x_splits_into_three_and_halves_the_middle() -> None:
    segments = _run([_group(1, _speed(90_000, 120_000, 2))])
    assert _edges(segments) == [
        (0, 90_000, 0, 2700),
        (90_000, 120_000, 2700, 3150),
        (120_000, 300_000, 3150, 8550),
    ]
    assert (segments[1].speed.num, segments[1].speed.den) == (2, 1)


def test_later_speed_replaces_earlier_on_the_overlap_only() -> None:
    segments = _run([_group(1, _speed(10_000, 20_000, 2)), _group(2, _speed(15_000, 25_000, 3))])
    assert [(s.src_in_ms, s.src_out_ms, s.speed.num) for s in segments] == [
        (0, 10_000, 1),
        (10_000, 15_000, 2),
        (15_000, 25_000, 3),
        (25_000, 300_000, 1),
    ]
    assert [s.out_out_frame for s in segments] == [300, 375, 475, 8725]


def test_disabled_group_is_skipped_and_replay_is_repeatable() -> None:
    groups = [_group(1, _cut(0, 30_000), enabled=False), _group(2, _speed(0, 1000, 2))]
    first = replay(_source(), TRANSCRIPT_SHA, WORDS, list(WORDS), groups)
    again = replay(_source(), TRANSCRIPT_SHA, WORDS, list(WORDS), groups)
    assert first.applied_groups == ["g_0002"]
    assert timeline_hash(first) == timeline_hash(again)


@pytest.mark.parametrize(
    ("ms", "frame"),
    [(150, 5), (250, 8), (50, 2), (49, 1)],  # 4.5 -> 5 (banker's would give 4)
)
def test_frame_rounding_is_half_up_at_30_fps(ms: int, frame: int) -> None:
    assert _run([_group(1, _cut(0, ms))])[0].src_in_frame == frame


@pytest.mark.parametrize(
    ("ms", "frame"),
    [(16, 0), (17, 1), (50, 1), (51, 2), (1001, 30), (300_000, 8991)],
)
def test_frame_rounding_at_29_97_fps(ms: int, frame: int) -> None:
    source = _source(duration_ms=400_000, fps=(30_000, 1001))  # longer than the largest cut
    segments = _run([_group(1, _cut(0, ms))], source)
    assert segments[0].src_in_frame == frame


def test_output_frames_round_half_up_once_per_segment() -> None:
    segments = _run([_group(1, _speed(0, 100, 2))])  # 3 source frames at 2x = 1.5 -> 2
    assert _edges(segments)[:2] == [(0, 100, 0, 2), (100, 300_000, 2, 8999)]


def test_reorder_moves_a_block_after_a_word() -> None:
    move = OpReorder(
        block=Anchor(first_word="w_0001", last_word="w_0001"), after_word="w_0003", why=WHY
    )
    segments = _run([_group(1, move)], _source(duration_ms=4000))
    assert [(s.src_in_ms, s.src_out_ms) for s in segments] == [
        (1000, 3000),
        (0, 1000),
        (3000, 4000),
    ]
    assert [s.out_in_frame for s in segments] == [0, 60, 90]


def test_reorder_with_no_anchor_word_moves_the_block_to_the_start() -> None:
    move = OpReorder(
        block=Anchor(first_word="w_0003", last_word="w_0003"), after_word=None, why=WHY
    )
    segments = _run([_group(1, move)], _source(duration_ms=4000))
    assert [(s.src_in_ms, s.src_out_ms) for s in segments] == [
        (2000, 3000),
        (0, 2000),
        (3000, 4000),
    ]


def test_reorder_after_a_cut_uses_original_word_times() -> None:
    move = OpReorder(
        block=Anchor(first_word="w_0004", last_word="w_0004"), after_word=None, why=WHY
    )
    segments = _run([_group(1, _cut(1000, 2000)), _group(2, move)], _source(duration_ms=4000))
    assert [(s.src_in_ms, s.src_out_ms) for s in segments] == [
        (3000, 4000),
        (0, 1000),
        (2000, 3000),
    ]


def test_reorder_with_an_unknown_word_raises_unknown_word() -> None:
    move = OpReorder(
        block=Anchor(first_word="w_9999", last_word="w_9999"), after_word=None, why=WHY
    )
    with pytest.raises(ReplayError) as error:
        _run([_group(1, move)], _source(duration_ms=4000))
    assert error.value.code == "UNKNOWN_WORD"


def test_reorder_after_a_word_inside_the_block_raises_reorder_into_self() -> None:
    move = OpReorder(
        block=Anchor(first_word="w_0001", last_word="w_0003"), after_word="w_0002", why=WHY
    )
    with pytest.raises(ReplayError) as error:
        _run([_group(1, move)], _source(duration_ms=4000))
    assert error.value.code == "REORDER_INTO_SELF"


def _timeline(
    groups: list[EditGroup],
    source: Source | None = None,
    words: dict[str, tuple[int, int]] | None = None,
) -> Timeline:
    timeline = replay(
        source or _source(duration_ms=4000),
        TRANSCRIPT_SHA,
        words or WORDS,
        list(words or WORDS),
        groups,
    )
    assert_valid_timeline(timeline)
    return timeline


def _caption(first: str = "w_0002", last: str = "w_0003", **style: str) -> OpCaption:
    return OpCaption(
        caption_id="cap_0001",
        anchor=Anchor(first_word=first, last_word=last),
        text="Hi",
        style=Style(**style),  # type: ignore[arg-type]
        why=WHY,
    )


def _span(timeline: Timeline) -> tuple[str, int | None, int | None]:
    caption = timeline.captions[0]
    return caption.status, caption.out_in_frame, caption.out_out_frame


def test_caption_is_placed_from_its_words() -> None:
    timeline = _timeline([_group(1, _caption())])
    assert _span(timeline) == ("shown", 30, 90)
    assert timeline.captions[0].group_id == "g_0001"


def test_caption_over_cut_words_is_hidden_with_null_frames() -> None:
    timeline = _timeline([_group(1, _caption()), _group(2, _cut(1000, 3000))])
    assert _span(timeline) == ("hidden", None, None)


def test_caption_with_some_words_cut_is_partial() -> None:
    timeline = _timeline([_group(1, _caption()), _group(2, _cut(2000, 3000))])
    assert _span(timeline) == ("partial", 30, 60)


def test_caption_follows_a_speed_change() -> None:
    timeline = _timeline([_group(1, _caption()), _group(2, _speed(0, 2000, 2))])
    assert _span(timeline) == ("shown", 15, 60)


def test_switching_off_the_cut_group_shows_the_caption_again() -> None:
    cut = _group(2, _cut(1000, 3000))
    assert _span(_timeline([_group(1, _caption()), cut]))[0] == "hidden"
    off = cut.model_copy(update={"enabled": False})
    assert _span(_timeline([_group(1, _caption()), off])) == ("shown", 30, 90)


def test_style_op_overrides_only_the_fields_it_sets() -> None:
    restyle = OpStyle(caption_id="cap_0001", style=Style(color="red"), why=WHY)
    timeline = _timeline([_group(1, _caption(color="white", size="m")), _group(2, restyle)])
    style = timeline.captions[0].style
    assert (style.color, style.size) == ("red", "m")


def test_style_for_a_missing_caption_is_skipped_with_a_warning() -> None:
    restyle = OpStyle(caption_id="cap_0001", style=Style(color="red"), why=WHY)
    off = _group(1, _caption(), enabled=False)
    timeline = _timeline([off, _group(2, restyle)])
    assert timeline.captions == []
    assert [(w.code, w.group_id) for w in timeline.warnings] == [("STYLE_TARGET_MISSING", "g_0002")]


def test_relative_caption_size_must_be_resolved_before_replay() -> None:
    with pytest.raises(ReplayError) as error:
        _timeline([_group(1, _caption(size="bigger"))])
    assert error.value.code == "UNRESOLVED_RELATIVE_SIZE"


def test_worked_example_caption_after_cutting_the_first_30_seconds() -> None:
    words = {
        "w_0118": (42010, 42390),
        "w_0119": (42390, 42600),
        "w_0120": (42600, 42800),
        "w_0121": (42800, 44390),
    }
    caption = _caption("w_0118", "w_0121", color="white", size="m")
    restyle = OpStyle(caption_id="cap_0001", style=Style(color="red"), why=WHY)
    groups = [_group(1, caption), _group(2, _cut(0, 30_000)), _group(3, restyle)]
    timeline = _timeline(groups, _source(), words)
    assert _span(timeline) == ("shown", 360, 432)
    assert timeline.captions[0].style.color == "red"


# ---- Caption rules: hidden is kept (D19), partial shows over what is left (D18), 0.7 s minimum (D20)


def test_hidden_caption_is_kept_in_the_timeline_not_deleted() -> None:
    timeline = _timeline([_group(1, _caption()), _group(2, _cut(1000, 3000))])
    assert [(c.caption_id, c.status) for c in timeline.captions] == [("cap_0001", "hidden")]
    assert timeline.captions[0].min_display_extended is False


def test_caption_with_its_first_words_cut_starts_at_the_first_word_left() -> None:
    timeline = _timeline([_group(1, _caption("w_0001", "w_0003")), _group(2, _cut(0, 1000))])
    assert _span(timeline) == ("partial", 0, 60)


def test_caption_with_middle_words_cut_spans_from_first_to_last_word_left() -> None:
    timeline = _timeline([_group(1, _caption("w_0001", "w_0004")), _group(2, _cut(1000, 3000))])
    assert _span(timeline) == ("partial", 0, 60)


def _short(
    start: int = 0,
    end: int = 200,
    more: tuple[EditGroup, ...] = (),
    source: Source | None = None,
) -> Timeline:
    """A caption over one short word (0.2 s by default), under the 0.7 s minimum."""
    return _timeline(
        [_group(1, _caption("w_0001", "w_0001")), *more],
        source or _source(duration_ms=4000),
        {"w_0001": (start, end)},
    )


def _extended(timeline: Timeline) -> bool:
    return timeline.captions[0].min_display_extended


def test_short_caption_is_stretched_to_21_frames_and_flagged() -> None:
    timeline = _short()
    assert _span(timeline) == ("shown", 0, 21)
    assert _extended(timeline)


def test_the_start_of_a_stretched_caption_does_not_move() -> None:
    timeline = _short(start=1000, end=1100)
    assert _span(timeline) == ("shown", 30, 51)


def test_caption_of_exactly_the_minimum_is_not_flagged() -> None:
    timeline = _short(start=0, end=700)
    assert _span(timeline) == ("shown", 0, 21)
    assert not _extended(timeline)


def test_caption_longer_than_the_minimum_is_untouched() -> None:
    timeline = _timeline([_group(1, _caption())])
    assert _span(timeline) == ("shown", 30, 90)
    assert not _extended(timeline)


def test_stretching_stops_at_the_end_of_the_segment_before_a_cut() -> None:
    timeline = _short(start=800, end=900, more=(_group(2, _cut(1000, 2000)),))
    assert _span(timeline) == ("shown", 24, 30)  # wants 45, the segment ends at frame 30
    assert _extended(timeline)


def test_stretching_stops_at_the_end_of_the_video() -> None:
    timeline = _short(start=3900, end=3950)
    assert _span(timeline) == ("shown", 117, 120)
    assert _extended(timeline)


@pytest.mark.parametrize(
    ("fps", "frames"),
    [((30, 1), 21), ((25, 1), 18), ((12, 1), 9), ((30_000, 1001), 21), ((24_000, 1001), 17)],
)
def test_minimum_display_is_rounded_up_so_it_is_never_under_0_7_seconds(
    fps: tuple[int, int], frames: int
) -> None:
    timeline = _short(source=_source(duration_ms=4000, fps=fps))
    assert _span(timeline)[2] == frames


# ---- Sub-frame slivers are dropped with a warning, never a crash (found by the property tests)


def _sliver_source() -> Source:
    return _source(duration_ms=20_000, fps=(24, 1))


def test_a_sliver_shorter_than_one_source_frame_is_dropped_with_a_warning() -> None:
    timeline = _timeline([_group(1, _cut(1, 10_000))], _sliver_source())  # keeps [0,1] and the rest
    assert [(s.src_in_ms, s.src_out_ms) for s in timeline.segments] == [(10_000, 20_000)]
    assert [(w.code, w.group_id) for w in timeline.warnings] == [
        ("SUB_FRAME_SEGMENT_DROPPED", None)
    ]
    assert timeline.segments[0].out_in_frame == 0  # the sliver leaves no gap


def test_a_segment_that_lasts_less_than_one_output_frame_is_dropped() -> None:
    timeline = _timeline([_group(1, _speed(0, 42, 4))], _source(duration_ms=4000, fps=(24, 1)))
    assert [(s.src_in_ms, s.src_out_ms) for s in timeline.segments] == [(42, 4000)]  # 1 frame at 4x
    assert [w.code for w in timeline.warnings] == ["SUB_FRAME_SEGMENT_DROPPED"]


def test_when_only_a_sliver_is_left_the_timeline_is_empty_but_valid() -> None:
    timeline = _timeline([_group(1, _cut(1, 2000))], _source(duration_ms=2000, fps=(24, 1)))
    assert timeline.segments == []
    assert (timeline.duration.out_frames, timeline.duration.ms) == (0, 0)


def test_a_caption_on_a_dropped_sliver_is_hidden() -> None:
    cut = _group(2, _cut(1, 4000))
    timeline = _timeline([_group(1, _caption("w_0001", "w_0001")), cut], words={"w_0001": (0, 1)})
    assert _span(timeline) == ("hidden", None, None)


def test_a_normal_timeline_has_no_warnings() -> None:
    assert _timeline([_group(1, _cut(0, 1000)), _group(2, _speed(1000, 2000, 2))]).warnings == []


def test_a_later_speed_that_covers_an_earlier_one_replaces_it() -> None:
    segments = _run([_group(1, _speed(10_000, 20_000, 2)), _group(2, _speed(5_000, 25_000, 3))])
    assert [(s.src_in_ms, s.src_out_ms, s.speed.num) for s in segments] == [
        (0, 5_000, 1),
        (5_000, 25_000, 3),
        (25_000, 300_000, 1),
    ]


def test_switching_the_later_speed_off_brings_the_earlier_one_back() -> None:
    groups = [
        _group(1, _speed(10_000, 20_000, 2)),
        _group(2, _speed(15_000, 25_000, 3), enabled=False),
    ]
    assert _edges(_run(groups)) == _edges(_run([_group(1, _speed(10_000, 20_000, 2))]))
