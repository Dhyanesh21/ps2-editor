"""Clarify (M4): pending questions, answer matching, the re-ask, and repeat protection.

The question under test is the real one the resolver asks for "cut the part about pricing":
three options, ids o_w_0007_w_0007 / o_w_0017_w_0017 / o_w_0033_w_0033, labels starting with the
CURRENT time of the hit (0:09, 0:24, 0:48).
"""

from collections.abc import Sequence

import pytest

from app.engine.clarify import (
    check_repeat,
    is_stale,
    match_answer,
    reask,
    start_question,
    with_choice,
)
from app.engine.history import History, add_group, undo
from app.engine.models import (
    Clarification,
    Intent,
    Option,
    ParseResult,
    PendingQuestion,
    TimeTarget,
    WordsTarget,
)
from app.engine.resolver import resolve_intent
from app.engine.validator import LanguageError
from app.parser.timeexpr import parse
from tests.fixtures.fake_transcript import VIEW, cut, history_of, speed, timeline_of

FIRST, SECOND, THIRD = "o_w_0007_w_0007", "o_w_0017_w_0017", "o_w_0033_w_0033"
PARSE = ParseResult(intents=[Intent(op="cut", target=WordsTarget(quote="pricing"))])
HASH = "h" * 64


class FakeDecider:
    """Records what it was asked. `pick` / `yes` are the answers it gives."""

    def __init__(self, pick: str | None = None, yes: bool | None = None) -> None:
        self.pick, self.yes = pick, yes
        self.calls: list[str] = []

    def pick_one(self, text: str, options: Sequence[Option]) -> str | None:
        self.calls.append(text)
        return self.pick

    def yes_no(self, question: str, text: str) -> bool | None:
        self.calls.append(text)
        return self.yes


def pricing_question() -> Clarification:
    result = resolve_intent(
        PARSE.intents[0],
        instruction="cut the part about pricing",
        part_index=0,
        timeline=timeline_of(history_of()),
        view=VIEW,
        history=History(),
        parse_time=parse,
    )
    assert isinstance(result, Clarification)
    return result


def pending(asked: int = 1) -> PendingQuestion:
    question = start_question(
        pricing_question(),
        instruction="cut the part about pricing",
        parse=PARSE,
        choices={},
        timeline_hash=HASH,
    )
    return question.model_copy(update={"asked": asked})


def answer(text: str, decider: FakeDecider | None = None) -> str | None:
    return match_answer(text, pending(), decider or FakeDecider(), parse)


# ---------------- start_question ----------------
def test_start_question_keeps_everything_needed_to_resume() -> None:
    p = pending()
    assert p.kind == "pick_one"
    assert p.asked == 1
    assert p.part_index == 0
    assert p.instruction == "cut the part about pricing"
    assert p.parse == PARSE
    assert p.timeline_hash == HASH
    assert [o.option_id for o in p.options] == [FIRST, SECOND, THIRD]
    assert p.question.endswith("Which one do you mean?")


def test_start_question_remembers_the_part_and_earlier_choices() -> None:
    clar = pricing_question().model_copy(update={"part_index": 2})
    p = start_question(
        clar, instruction="x", parse=PARSE, choices={0: "o_w_0001_w_0001"}, timeline_hash=HASH
    )
    assert p.part_index == 2
    assert p.choices == {0: "o_w_0001_w_0001"}


def test_a_yes_no_question_is_recognised_by_its_options() -> None:
    clar = Clarification(
        question="Cut again?",
        options=[Option(option_id="yes", label="Yes"), Option(option_id="no", label="No")],
        part_index=0,
    )
    p = start_question(clar, instruction="x", parse=PARSE, choices={}, timeline_hash=HASH)
    assert p.kind == "yes_no"


# ---------------- match_answer: label, ordinal, time, decider (in that order) ----------------
def test_answer_by_label_any_case_without_the_decider() -> None:
    decider = FakeDecider()
    assert answer("0:24 'THE PRICING FOR TEAMS SCALES'", decider) == SECOND
    assert decider.calls == []


@pytest.mark.parametrize(
    ("text", "want"),
    [
        ("the second one", SECOND),
        ("second", SECOND),
        ("2", SECOND),
        ("2nd", SECOND),
        ("the first", FIRST),
        ("1st", FIRST),
        ("first one", FIRST),
        ("last", THIRD),
        ("the last one", THIRD),
        ("third", THIRD),
        ("the 3rd one", THIRD),
        ("Option 2", SECOND),
    ],
)
def test_answer_by_ordinal_without_the_decider(text: str, want: str) -> None:
    decider = FakeDecider()
    assert answer(text, decider) == want
    assert decider.calls == []


@pytest.mark.parametrize("text", ["the fourth one", "7", "0", "fifth"])
def test_an_ordinal_past_the_options_is_not_guessed(text: str) -> None:
    decider = FakeDecider(pick=FIRST)
    assert answer(text, decider) is None
    assert decider.calls == []


@pytest.mark.parametrize(
    ("text", "want"),
    [
        ("the one at 0:24", SECOND),
        ("0:48", THIRD),
        ("at 0:09", FIRST),
        ("the one at 0:24 please", SECOND),
    ],
)
def test_answer_by_time_matches_the_current_time_of_the_hit(text: str, want: str) -> None:
    decider = FakeDecider()
    assert answer(text, decider) == want
    assert decider.calls == []


def test_a_time_no_option_is_at_falls_through_to_the_decider() -> None:
    decider = FakeDecider(pick=None)
    assert answer("the one at 5:00", decider) is None
    assert decider.calls == ["the one at 5:00"]


def test_anything_else_goes_to_the_decider() -> None:
    decider = FakeDecider(pick=SECOND)
    assert answer("the one about teams", decider) == SECOND
    assert decider.calls == ["the one about teams"]


def test_a_decider_id_that_is_not_an_option_is_refused() -> None:
    assert answer("whatever", FakeDecider(pick="o_made_up")) is None


def test_the_decider_not_understanding_is_none() -> None:
    assert answer("hmm", FakeDecider(pick=None)) is None


def test_empty_text_is_none() -> None:
    assert answer("   ", FakeDecider(pick=None)) is None


# ---------------- match_answer: yes/no ----------------
def yes_no_pending() -> PendingQuestion:
    clar = Clarification(
        question="Cut again?",
        options=[Option(option_id="yes", label="Yes"), Option(option_id="no", label="No")],
        part_index=0,
    )
    return start_question(clar, instruction="x", parse=PARSE, choices={}, timeline_hash=HASH)


@pytest.mark.parametrize(("text", "want"), [("yes", "yes"), ("No", "no"), ("YES.", "yes")])
def test_yes_no_by_label_without_the_decider(text: str, want: str) -> None:
    decider = FakeDecider()
    assert match_answer(text, yes_no_pending(), decider, parse) == want
    assert decider.calls == []


@pytest.mark.parametrize(("said", "want"), [(True, "yes"), (False, "no"), (None, None)])
def test_yes_no_falls_back_to_the_decider(said: bool | None, want: str | None) -> None:
    decider = FakeDecider(yes=said)
    assert match_answer("yeah go on then", yes_no_pending(), decider, parse) == want
    assert decider.calls == ["yeah go on then"]


def test_a_yes_no_question_does_not_read_ordinals() -> None:
    decider = FakeDecider(yes=None)
    assert match_answer("the second one", yes_no_pending(), decider, parse) is None


# ---------------- re-ask once, then give up ----------------
def test_the_first_miss_asks_again_with_the_same_options() -> None:
    again = reask(pending(asked=1))
    assert again.asked == 2
    assert again.options == pending().options
    assert again.question == pending().question
    assert again.parse == PARSE


def test_the_second_miss_is_answer_not_understood() -> None:
    with pytest.raises(LanguageError) as error:
        reask(pending(asked=2))
    assert error.value.code == "ANSWER_NOT_UNDERSTOOD"
    assert error.value.message


def test_a_question_whose_timeline_changed_is_stale() -> None:
    assert not is_stale(pending(), HASH)
    assert is_stale(pending(), "z" * 64)


def test_with_choice_records_the_answer_for_that_part_only() -> None:
    p = start_question(
        pricing_question().model_copy(update={"part_index": 1}),
        instruction="x",
        parse=PARSE,
        choices={0: "o_w_0001_w_0001"},
        timeline_hash=HASH,
    )
    assert with_choice(p, SECOND) == {0: "o_w_0001_w_0001", 1: SECOND}
    assert p.choices == {0: "o_w_0001_w_0001"}  # the question itself is unchanged


# ---------------- repeat protection ----------------
INSTRUCTION = "Remove 0:30-0:40"


def repeated_cut(instruction: str = INSTRUCTION, history: History | None = None) -> History:
    return add_group(history or History(), instruction, [cut(30_000, 40_000)])


def second_ops(instruction: str, history: History) -> list:  # type: ignore[type-arg]
    result = resolve_intent(
        Intent(op="cut", target=TimeTarget(time_text="0:30-0:40")),
        instruction=instruction,
        part_index=0,
        timeline=timeline_of(history),
        view=VIEW,
        history=history,
        parse_time=parse,
    )
    assert isinstance(result, list)
    return result


def test_the_same_instruction_twice_asks_before_cutting_again() -> None:
    history = repeated_cut()
    question = check_repeat(INSTRUCTION, history, second_ops(INSTRUCTION, history))
    assert isinstance(question, Clarification)
    assert [o.option_id for o in question.options] == ["yes", "no"]
    assert "Remove 0:30-0:40" in question.question
    assert "(current time)" in question.question
    assert "0:40-0:50" in question.question  # what it would cut now, in original time


def test_the_repeat_check_ignores_case_and_punctuation() -> None:
    history = repeated_cut()
    ops = second_ops(INSTRUCTION, history)
    assert check_repeat("remove 0:30-0:40.", history, ops) is not None


def test_a_different_instruction_is_not_a_repeat() -> None:
    history = repeated_cut()
    assert check_repeat("Cut 0:10-0:20", history, second_ops(INSTRUCTION, history)) is None


def test_an_empty_history_is_not_a_repeat() -> None:
    assert check_repeat(INSTRUCTION, History(), [cut(30_000, 40_000)]) is None


def test_only_the_last_edit_counts() -> None:
    history = add_group(repeated_cut(), "Cut 0:10-0:20", [cut(10_000, 20_000)])
    assert check_repeat(INSTRUCTION, history, second_ops(INSTRUCTION, history)) is None


def test_an_undone_edit_is_not_a_repeat() -> None:
    history = undo(repeated_cut())
    assert check_repeat(INSTRUCTION, history, [cut(30_000, 40_000)]) is None


def test_the_same_instruction_hitting_the_same_original_time_is_a_conflict() -> None:
    history = add_group(History(), "cut 0:30-0:40 in the original", [cut(30_000, 40_000)])
    with pytest.raises(LanguageError) as error:
        check_repeat("cut 0:30-0:40 in the original", history, [cut(30_000, 40_000)])
    assert error.value.code == "CONFLICTS_WITH_EDIT"


def test_provenance_does_not_make_two_equal_edits_look_different() -> None:
    history = add_group(History(), "cut 0:30-0:40 in the original", [cut(30_000, 40_000)])
    other_why = cut(30_000, 40_000).model_copy(
        update={"why": cut(0, 1).why.model_copy(update={"matched": "elsewhere"})}
    )
    with pytest.raises(LanguageError):
        check_repeat("cut 0:30-0:40 in the original", history, [other_why])


def test_a_repeated_cut_asks_to_cut_the_next_10s_too() -> None:
    history = repeated_cut()
    question = check_repeat(INSTRUCTION, history, second_ops(INSTRUCTION, history))
    assert isinstance(question, Clarification)
    assert question.question == (
        "You just cut 'Remove 0:30-0:40' (current time). Sending it again would cut the next "
        "10 s too (original 0:40-0:50). Cut it too?"
    )


def test_a_repeated_speed_keeps_the_general_wording() -> None:
    history = add_group(History(), "speed up 0:10-0:20 by 2x", [speed(10_000, 20_000, 2)])
    question = check_repeat("speed up 0:10-0:20 by 2x", history, [speed(10_000, 25_000, 2)])
    assert isinstance(question, Clarification)
    assert question.question.startswith("You already asked 'speed up 0:10-0:20 by 2x'")
