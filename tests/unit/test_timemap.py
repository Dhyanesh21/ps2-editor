"""Time mapping (M2, M4): original <-> output ms through cuts, speed and reorder."""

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
from app.engine.timemap import TimeMapError, output_to_source, source_to_output
from tests.fixtures.schema import assert_valid_timeline

WHY = Provenance(instruction="test")
WORDS = {
    "w_0001": (0, 1000),
    "w_0002": (1000, 2000),
    "w_0003": (2000, 3000),
    "w_0004": (3000, 4000),
}


def _timeline(*ops: Operation, duration_ms: int = 300_000) -> Timeline:
    source = Source(
        source_id="src_test",
        sha256="b" * 64,
        duration_ms=duration_ms,
        fps=Rational(num=30, den=1),
        width=1920,
        height=1080,
        has_audio=True,
        vfr_normalised=False,
    )
    groups = [
        EditGroup(group_id=f"g_{n:04d}", seq=n, instruction="step", ops=[op])
        for n, op in enumerate(ops, start=1)
    ]
    timeline = replay(source, "a" * 64, WORDS, list(WORDS), groups)
    assert_valid_timeline(timeline)
    return timeline


def _cut(start: int, end: int) -> OpCut:
    return OpCut(src_ms=(start, end), why=WHY)


def _speed(start: int, end: int, num: int) -> OpSpeed:
    return OpSpeed(src_ms=(start, end), num=num, den=1, why=WHY)


def test_no_edits_maps_every_moment_to_itself() -> None:
    timeline = _timeline()
    assert source_to_output(12_345, timeline) == [12_345]
    assert output_to_source(12_345, timeline) == 12_345


def test_cut_moment_has_no_output_time() -> None:
    timeline = _timeline(_cut(0, 30_000))
    assert source_to_output(10_000, timeline) == []
    assert source_to_output(30_000, timeline) == [0]


def test_cutting_the_first_30_seconds_shifts_everything_by_30_seconds() -> None:
    timeline = _timeline(_cut(0, 30_000))
    assert source_to_output(42_000, timeline) == [12_000]
    assert output_to_source(12_000, timeline) == 42_000


def test_2x_segment_plays_in_half_the_time_in_both_directions() -> None:
    timeline = _timeline(_speed(90_000, 120_000, 2))
    assert source_to_output(105_000, timeline) == [97_500]
    assert output_to_source(97_500, timeline) == 105_000
    assert source_to_output(120_000, timeline) == [105_000]


def test_a_moment_on_a_segment_edge_belongs_to_the_next_segment() -> None:
    timeline = _timeline(_speed(90_000, 120_000, 2))
    assert output_to_source(105_000, timeline) == 120_000
    assert (
        output_to_source(104_999, timeline) == 119_998
    )  # last ms of the 2x segment, 2 ms of source each


def test_whole_seconds_round_trip_through_cuts_and_speed() -> None:
    timeline = _timeline(_cut(0, 30_000), _cut(160_000, 178_000), _speed(90_000, 120_000, 2))
    for second in (30, 60, 90, 100, 119, 120, 150, 178, 200, 299):
        (out_ms,) = source_to_output(second * 1000, timeline)
        assert output_to_source(out_ms, timeline) == second * 1000


def test_reorder_maps_through_the_new_play_order() -> None:
    move = OpReorder(
        block=Anchor(first_word="w_0001", last_word="w_0001"), after_word="w_0003", why=WHY
    )
    timeline = _timeline(move, duration_ms=4000)  # plays 1000-3000, then 0-1000, then 3000-4000
    assert source_to_output(500, timeline) == [2500]
    assert output_to_source(2500, timeline) == 500
    assert output_to_source(0, timeline) == 1000
    assert source_to_output(3500, timeline) == [3500]


def test_a_moment_played_twice_gives_every_output_time_in_order() -> None:
    timeline = _timeline(duration_ms=4000)
    first = timeline.segments[0]
    again = first.model_copy(update={"seg_id": "s002", "out_in_frame": 120, "out_out_frame": 240})
    doubled = timeline.model_copy(update={"segments": [first, again]})
    assert source_to_output(1000, doubled) == [1000, 5000]


@pytest.mark.parametrize("out_ms", [-1, 4000, 99_999])
def test_output_time_outside_the_video_raises_out_of_range(out_ms: int) -> None:
    with pytest.raises(TimeMapError) as error:
        output_to_source(out_ms, _timeline(duration_ms=4000))
    assert error.value.code == "OUT_OF_RANGE"
