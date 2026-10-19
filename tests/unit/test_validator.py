"""Validator (M4): checks on an Intent before it is resolved, and on Operations after.

Fixture: tests/fixtures/fake_transcript.py (60 s, 30 fps). Times are ORIGINAL ms.
`siblings` are the operations of the other parts of the SAME instruction.
"""

import pytest

from app.engine.models import Anchor, Intent, OpMute, OpReorder
from app.engine.validator import LanguageError, validate_intent, validate_ops
from tests.fixtures.fake_transcript import VIEW, cut, history_of, speed, timeline_of, why, wid

TIMELINE = timeline_of(history_of())


def mute(first: int, last: int) -> OpMute:
    return OpMute(op="mute", anchor=Anchor(first_word=wid(first), last_word=wid(last)), why=why())


def code_of_intent(intent: Intent) -> str:
    with pytest.raises(LanguageError) as error:
        validate_intent(intent)
    return error.value.code


# ---------------- validate_intent ----------------
def test_not_an_edit_says_why() -> None:
    with pytest.raises(LanguageError) as error:
        validate_intent(Intent(op="not_an_edit", reason="a question about the weather"))
    assert error.value.code == "NOT_AN_EDIT"
    assert "weather" in error.value.message


def test_not_an_edit_without_a_reason_still_has_a_message() -> None:
    with pytest.raises(LanguageError) as error:
        validate_intent(Intent(op="not_an_edit"))
    assert error.value.code == "NOT_AN_EDIT"
    assert error.value.message


@pytest.mark.parametrize(
    "op",
    [
        "auto_caption",
        "remove_fillers",
        "remove_silences",
        "protect_pause",
    ],
)
def test_ops_not_done_yet_are_unsupported(op: str) -> None:
    assert code_of_intent(Intent(op=op)) == "UNSUPPORTED"  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "op",
    [
        "cut",
        "keep_only",
        "speed",
        "mute",
        "bleep",
        "reorder",
        "music",
        "caption",
        "style_caption",
        "undo",
        "redo",
        "render",
        "restore",
    ],
)
def test_supported_ops_pass(op: str) -> None:
    validate_intent(Intent(op=op, factor=2.0, factor_mode="absolute"))  # type: ignore[arg-type]


@pytest.mark.parametrize("factor", [10, 4.01, 0.2, 0.1, 0, -2])
def test_absolute_speed_outside_the_limits(factor: float) -> None:
    assert code_of_intent(Intent(op="speed", factor=factor, factor_mode="absolute")) == (
        "SPEED_OUT_OF_LIMITS"
    )


@pytest.mark.parametrize("factor", [0.25, 0.5, 1, 1.5, 2, 4])
def test_absolute_speed_on_the_limits_passes(factor: float) -> None:
    validate_intent(Intent(op="speed", factor=factor, factor_mode="absolute"))


def test_a_relative_factor_is_judged_on_the_result_not_on_the_words() -> None:
    validate_intent(Intent(op="speed", factor=10, factor_mode="relative"))  # 10x of 0.25x is fine


def test_a_relative_factor_of_zero_or_less_is_still_rejected() -> None:
    assert code_of_intent(Intent(op="speed", factor=0, factor_mode="relative")) == (
        "SPEED_OUT_OF_LIMITS"
    )


def test_speed_without_a_factor_is_left_to_the_resolver() -> None:
    validate_intent(Intent(op="speed"))


# ---------------- validate_ops: speed limits on the FINAL speed ----------------
def code_of_ops(ops: list, **kw: object) -> str:  # type: ignore[type-arg]
    with pytest.raises(LanguageError) as error:
        validate_ops(ops, timeline=TIMELINE, view=VIEW, **kw)  # type: ignore[arg-type]
    return error.value.code


@pytest.mark.parametrize(("num", "den"), [(1, 4), (4, 1), (1, 1), (3, 2)])
def test_final_speed_inside_the_limits(num: int, den: int) -> None:
    validate_ops([speed(0, 10_000, num, den)], timeline=TIMELINE, view=VIEW)


@pytest.mark.parametrize(("num", "den"), [(5, 1), (6, 1), (1, 5), (9, 2), (249, 1000)])
def test_final_speed_outside_the_limits(num: int, den: int) -> None:
    assert code_of_ops([speed(0, 10_000, num, den)]) == "SPEED_OUT_OF_LIMITS"


def test_a_relative_speed_that_stacks_past_4x_is_caught() -> None:
    # the resolver turns "3x faster" over an existing 2x into 6/1
    assert code_of_ops([speed(0, 10_000, 6)]) == "SPEED_OUT_OF_LIMITS"


# ---------------- validate_ops: WOULD_REMOVE_EVERYTHING ----------------
def test_cutting_the_whole_video_is_refused() -> None:
    assert code_of_ops([cut(0, 60_000)]) == "WOULD_REMOVE_EVERYTHING"


def test_leaving_less_than_a_frame_counts_as_everything() -> None:
    assert code_of_ops([cut(0, 59_999)]) == "WOULD_REMOVE_EVERYTHING"


def test_leaving_a_few_frames_is_allowed() -> None:
    validate_ops([cut(0, 59_900)], timeline=TIMELINE, view=VIEW)


def test_two_parts_that_together_cut_everything_are_refused() -> None:
    assert code_of_ops([cut(30_000, 60_000)], siblings=[cut(0, 30_000)]) == (
        "WOULD_REMOVE_EVERYTHING"
    )


def test_what_an_earlier_edit_already_cut_counts() -> None:
    timeline = timeline_of(history_of([cut(0, 30_000)]))
    with pytest.raises(LanguageError) as error:
        validate_ops([cut(30_000, 60_000)], timeline=timeline, view=VIEW)
    assert error.value.code == "WOULD_REMOVE_EVERYTHING"


def test_cutting_what_is_already_cut_removes_nothing_more() -> None:
    timeline = timeline_of(history_of([cut(0, 30_000)]))
    validate_ops([cut(0, 10_000)], timeline=timeline, view=VIEW)


def test_a_normal_cut_and_no_ops_pass() -> None:
    validate_ops([cut(10_000, 20_000)], timeline=TIMELINE, view=VIEW)
    validate_ops([], timeline=TIMELINE, view=VIEW)


# ---------------- validate_ops: CONFLICTS_WITH_EDIT (parts of one instruction) ----------------
def test_cut_and_speed_on_overlapping_ranges_conflict() -> None:
    assert code_of_ops([cut(10_000, 20_000)], siblings=[speed(15_000, 25_000, 2)]) == (
        "CONFLICTS_WITH_EDIT"
    )


def test_the_conflict_is_the_same_whichever_part_comes_first() -> None:
    assert code_of_ops([speed(15_000, 25_000, 2)], siblings=[cut(10_000, 20_000)]) == (
        "CONFLICTS_WITH_EDIT"
    )


def test_two_speeds_with_different_factors_on_overlapping_ranges_conflict() -> None:
    assert code_of_ops([speed(10_000, 20_000, 2)], siblings=[speed(15_000, 25_000, 3)]) == (
        "CONFLICTS_WITH_EDIT"
    )


def test_two_speeds_with_the_same_factor_agree() -> None:
    validate_ops(
        [speed(10_000, 20_000, 2)],
        timeline=TIMELINE,
        view=VIEW,
        siblings=[speed(15_000, 25_000, 2)],
    )


def test_two_cuts_that_overlap_agree() -> None:
    validate_ops(
        [cut(10_000, 20_000)], timeline=TIMELINE, view=VIEW, siblings=[cut(15_000, 25_000)]
    )


def test_ranges_that_only_touch_do_not_conflict() -> None:
    validate_ops(
        [cut(10_000, 20_000)], timeline=TIMELINE, view=VIEW, siblings=[speed(20_000, 30_000, 2)]
    )


def test_cut_over_muted_words_conflicts() -> None:
    # w_0007..w_0008 are spoken 9 000-12 500 ms
    assert code_of_ops([cut(10_000, 20_000)], siblings=[mute(7, 8)]) == "CONFLICTS_WITH_EDIT"


def test_mute_elsewhere_does_not_conflict() -> None:
    validate_ops([cut(30_000, 40_000)], timeline=TIMELINE, view=VIEW, siblings=[mute(7, 8)])


def test_speed_and_mute_on_the_same_words_agree() -> None:
    validate_ops([speed(9_000, 13_000, 2)], timeline=TIMELINE, view=VIEW, siblings=[mute(7, 8)])


def test_only_siblings_are_compared_not_the_ops_of_one_part() -> None:
    validate_ops([cut(10_000, 20_000), speed(15_000, 25_000, 2)], timeline=TIMELINE, view=VIEW)


def test_reorder_and_cut_over_the_same_words_conflict() -> None:
    move = OpReorder(
        block=Anchor(first_word=wid(21), last_word=wid(25)), after_word=None, why=why()
    )
    assert code_of_ops([move], siblings=[cut(31_000, 32_000)]) == "CONFLICTS_WITH_EDIT"
