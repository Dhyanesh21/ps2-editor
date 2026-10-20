"""Vague requests (A2b): "the boring part", "make it shorter" ask, with options our rules found.

On tests/fixtures/fillers.py (13.5 s, 30 fps). Nothing judges what is "boring": the options are
what the pause rule (A3b) and the filler rule (M6) would remove, each with what it saves, plus a
way out. The chosen option runs through that rule's own code, so it is cut exactly as
"shorten the silences" / "remove the um/uh" would be.
  pauses over 1 s   after 'everyone.' 3.0 s, after 'fast.' 1.5 s: 82 + 37 = 119 frames = 3.97 s
  um/uh/er          'Um,' 'uh,' 'Er,' 'uh,' = 12 + 12 + 9 + 9 = 42 frames = 1.4 s
                    (the 10 ms 'er' is under one frame and never counted)
"""

import pytest

from app.decider import MockDecider
from app.engine.apply import Deps, SessionState, apply_instruction
from app.engine.history import History
from app.engine.models import (
    Answer,
    Clarification,
    Intent,
    OpCut,
    Operation,
    ParseContext,
    ParseResult,
    VagueTarget,
)
from app.engine.resolver import resolve_intent
from app.engine.validator import LanguageError
from app.parser.timeexpr import parse
from tests.fixtures.fillers import DAMN, VIEW, bleep, history_of, source, timeline_of

BORING = "Remove the boring part"
SHORTER = "Make it shorter"
INTENTS = {
    BORING: Intent(op="cut", target=VagueTarget(hint="the boring part")),
    SHORTER: Intent(op="cut", target=VagueTarget(hint="make it shorter")),
    "Shorten the silences": Intent(op="remove_silences"),
    "Remove the fillers": Intent(op="remove_fillers"),
}
PAUSES = "Shorten 2 pauses over 1 s (saves 3.97 s)"
FILLERS = "Remove 4 um/uh/er (saves 1.4 s)"
NEITHER = "Neither: I'll give a time or a quote"


def resolve(
    intent: Intent, history: History | None = None, choice: str | None = None
) -> list[Operation] | Clarification:
    history = history if history is not None else History()
    return resolve_intent(
        intent,
        instruction=BORING,
        part_index=0,
        timeline=timeline_of(history),
        view=VIEW,
        history=history,
        parse_time=parse,
        choice=choice,
    )


def cuts(result: list[Operation] | Clarification) -> list[tuple[int, int]]:
    assert isinstance(result, list), result
    return [op.src_ms for op in result if isinstance(op, OpCut)]


# ---------------- the question ----------------
@pytest.mark.parametrize("text", [BORING, SHORTER])
def test_a_vague_cut_asks_with_the_options_our_rules_found(text: str) -> None:
    question = resolve(INTENTS[text])
    assert isinstance(question, Clarification)
    hint = INTENTS[text].target.hint  # type: ignore[union-attr]
    assert question.question == f"I cannot tell which part '{hint}' means. Do one of these instead?"
    assert [(o.option_id, o.label) for o in question.options] == [
        ("o_vague_pauses", PAUSES),
        ("o_vague_fillers", FILLERS),
        ("o_vague_none", NEITHER),
    ]


def test_a_vague_everything_asks_and_never_cuts() -> None:
    """Live 2026-10-20 (sessions/hard_06.yaml): Groq read "Cut everything" as a vague target.
    Even then the engine never cuts on a guess: it asks, like any vague request."""
    question = resolve(Intent(op="cut", target=VagueTarget(hint="everything")))
    assert isinstance(question, Clarification)
    assert "'everything'" in question.question


def test_choosing_the_pauses_shortens_them_like_the_pause_rule() -> None:
    result = resolve(INTENTS[BORING], choice="o_vague_pauses")
    assert cuts(result) == [(1633, 4367), (7633, 8867)]  # same edges as test_silences
    assert isinstance(result, list)
    assert all(op.why.instruction == BORING for op in result)
    assert all((op.why.decided_by or "").startswith("rule:silence_over_") for op in result)


def test_choosing_the_fillers_cuts_only_the_sure_ones() -> None:
    result = resolve(INTENTS[BORING], choice="o_vague_fillers")
    assert cuts(result) == [(0, 400), (5600, 6000), (9000, 9300), (10600, 10900)]
    assert isinstance(result, list)
    assert all(op.why.decided_by == "rule:filler_list" for op in result)  # no 'like' asked


def test_choosing_neither_is_cancelled() -> None:
    with pytest.raises(LanguageError) as error:
        resolve(INTENTS[BORING], choice="o_vague_none")
    assert error.value.code == "CANCELLED"


def test_an_option_with_nothing_to_remove_is_left_out() -> None:
    question = resolve(INTENTS[SHORTER], applied("Shorten the silences"))
    assert isinstance(question, Clarification)
    assert [o.option_id for o in question.options] == ["o_vague_fillers", "o_vague_none"]


def test_a_filler_next_to_a_bleep_is_not_counted() -> None:
    question = resolve(INTENTS[BORING], history_of([bleep(DAMN)]))
    assert isinstance(question, Clarification)
    assert question.options[1].label == "Remove 3 um/uh/er (saves 1.1 s)"


def test_nothing_any_rule_would_remove_is_still_nothing_to_target() -> None:
    history = applied("Shorten the silences", "Remove the fillers", "the second one")
    assert len(history.groups) == 2
    with pytest.raises(LanguageError) as error:
        resolve(INTENTS[BORING], history)
    assert error.value.code == "NOTHING_TO_TARGET"


# ---------------- through apply_instruction ----------------
class NoParser:
    def parse(self, instruction: str, context: ParseContext) -> ParseResult:
        raise AssertionError(f"the LLM parser should not be asked about {instruction!r}")


DEPS = Deps(
    route=lambda text: ParseResult(intents=[INTENTS[text]]) if text in INTENTS else None,
    parser=NoParser(),
    decider=MockDecider(),
    parse_time=parse,
)


def say(text: str, state: SessionState | None = None) -> tuple[Answer, SessionState]:
    state = state or SessionState(
        source=source(),
        transcript_sha256=VIEW.sha256,
        view=VIEW,
        history=History(),
        pending=None,
    )
    return apply_instruction(state, text, DEPS)


def applied(*texts: str) -> History:
    """The history after saying each text in turn (an answer to a question counts as one)."""
    state: SessionState | None = None
    for text in texts:
        _, state = say(text, state)
    assert state is not None and state.pending is None
    return state.history


def test_the_boring_part_asks_then_the_answer_applies_one_group() -> None:
    answer, state = say(BORING)
    assert answer.status == "needs_clarification" and state.history.groups == ()
    answer, state = say("the first one", state)
    assert answer.status == "applied"
    assert answer.summary == "Shortened 2 pauses to 250 ms. New length 0:09."
    assert len(state.history.groups) == 1 and state.history.groups[0].instruction == BORING


def test_make_it_shorter_after_the_pauses_offers_the_fillers_first() -> None:
    _, state = say("Shorten the silences")
    answer, state = say(SHORTER, state)
    assert answer.question is not None
    assert answer.question.options[0].option_id == "o_vague_fillers"
    answer, state = say("the first one", state)
    assert answer.status == "applied"
    assert answer.summary.startswith("Removed 4 filler words (er, uh, um).")


def test_neither_changes_nothing() -> None:
    _, state = say(BORING)
    answer, after = say("the third one", state)
    assert (answer.status, answer.code) == ("rejected", "CANCELLED")
    assert after.history.groups == () and after.pending is None
