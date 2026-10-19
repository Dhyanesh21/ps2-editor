"""Filler removal (M6, H2): um/uh/er always go, ambiguous 'like'/'you know' are shown first.

On tests/fixtures/fillers.py (30 fps). One batched decider call labels every ambiguous phrase;
if it flags any, nothing is cut until the user picks 'all' or 'only the sure ones'. A filler
that touches a bleeped word, or is shorter than a frame, is kept and reported, never cut through.
"""

from collections.abc import Sequence
from fractions import Fraction

import pytest

from app.decider import MockDecider
from app.engine.apply import Deps, SessionState, apply_instruction
from app.engine.hashing import timeline_hash
from app.engine.history import History, undo
from app.engine.models import (
    Answer,
    Intent,
    OpCut,
    ParseContext,
    ParseResult,
    TimeTarget,
    VagueTarget,
    WholeVideo,
)
from app.engine.resolver import snap_ms
from app.engine.timemap import source_to_output
from app.parser.timeexpr import parse
from tests.fixtures.fake_transcript import cut
from tests.fixtures.fillers import (
    DAMN,
    LIKE_FILLER,
    LIKE_TEA,
    UH_BLEEP,
    VIEW,
    YOU,
    bleep,
    history_of,
    source,
    timeline_of,
    wid,
)

SAY = "Remove the filler words"
SURE_CUTS = [(0, 400), (5600, 6000), (9000, 9300), (10600, 10900)]  # Um, uh, Er, uh
ALL_CUTS = sorted([*SURE_CUTS, (6600, 6900), (9900, 10500)])  # + 'like,' + 'you know.'
ALL_ID = f"o_fillers_{wid(LIKE_FILLER)}_{wid(YOU)}"
SURE_ID = "o_fillers_sure"


class NoParser:
    def parse(self, instruction: str, context: ParseContext) -> ParseResult:
        raise AssertionError(f"the LLM parser should not be asked about {instruction!r}")


class CountingDecider(MockDecider):
    """The mock's answers, counting the calls; `verdict` overrides every yes_no_many answer."""

    def __init__(self, verdict: bool | None | str = "mock") -> None:
        self.verdict = verdict
        self.many_calls: list[list[tuple[str, str]]] = []
        self.yes_no_calls = 0

    def yes_no(self, question: str, text: str) -> bool | None:
        self.yes_no_calls += 1
        return super().yes_no(question, text)

    def yes_no_many(
        self, question: str, items: Sequence[tuple[str, str]]
    ) -> dict[str, bool | None]:
        self.many_calls.append(list(items))
        if self.verdict == "mock":
            return super().yes_no_many(question, items)
        return {item_id: self.verdict for item_id, _ in items}  # type: ignore[misc]


def deps_with(decider: CountingDecider, intents: dict[str, Intent] | None = None) -> Deps:
    table = intents or {SAY: Intent(op="remove_fillers")}
    return Deps(
        route=lambda text: ParseResult(intents=[table[text]]) if text in table else None,
        parser=NoParser(),
        decider=decider,
        parse_time=parse,
    )


def state_of(history: History | None = None) -> SessionState:
    return SessionState(
        source=source(),
        transcript_sha256=VIEW.sha256,
        view=VIEW,
        history=history if history is not None else History(),
        pending=None,
    )


def say(
    text: str, state: SessionState | None = None, deps: Deps | None = None
) -> tuple[Answer, SessionState]:
    return apply_instruction(state or state_of(), text, deps or deps_with(CountingDecider()))


def cuts_of(answer: Answer) -> list[tuple[int, int]]:
    return sorted(op.src_ms for op in answer.ops if isinstance(op, OpCut))


def codes(answer: Answer) -> list[str]:
    return [w.code for w in answer.warnings]


# ---------------- the question ----------------
def test_flagged_ambiguous_fillers_ask_before_anything_is_cut() -> None:
    before = timeline_hash(timeline_of(History()))
    answer, after = say(SAY)
    assert answer.status == "needs_clarification"
    assert answer.timeline_hash == before
    assert after.history.groups == ()
    assert answer.question is not None
    assert [o.option_id for o in answer.question.options] == [ALL_ID, SURE_ID]
    assert [o.label for o in answer.question.options] == ["Remove all 6", "Only the 4 um/uh/er"]
    assert "I found 4 um/uh/er" in answer.question.question
    assert "0:06 'uh, it was, like, fast.'" in answer.question.question
    assert "0:09 'Er, you know.'" in answer.question.question


def test_ambiguous_phrases_go_to_one_batched_decider_call() -> None:
    decider = CountingDecider()
    say(SAY, deps=deps_with(decider))
    assert decider.yes_no_calls == 0
    assert len(decider.many_calls) == 1
    items = decider.many_calls[0]
    assert [item_id for item_id, _ in items] == [wid(LIKE_TEA), wid(LIKE_FILLER), wid(YOU)]
    texts = [text for _, text in items]
    assert texts == ["I [like] tea.", "uh, it was, [like,] fast.", "Er, [you know.]"]


def test_a_meaningful_like_is_never_offered() -> None:
    answer, _ = say(SAY)
    assert answer.question is not None
    assert "I like tea" not in answer.question.question
    assert wid(LIKE_TEA) not in answer.question.options[0].option_id


def test_an_unclear_verdict_is_shown_too() -> None:
    answer, _ = say(SAY, deps=deps_with(CountingDecider(verdict=None)))
    assert answer.question is not None
    assert answer.question.options[0].label == "Remove all 7"


def test_nothing_flagged_cuts_the_sure_ones_without_asking() -> None:
    answer, _ = say(SAY, deps=deps_with(CountingDecider(verdict=False)))
    assert answer.status == "applied"
    assert cuts_of(answer) == SURE_CUTS


# ---------------- the answer ----------------
def answer_with(choice: str, decider: CountingDecider | None = None) -> Answer:
    deps = deps_with(decider or CountingDecider())
    _, asked = say(SAY, deps=deps)
    answer, _ = say(choice, asked, deps)
    return answer


def test_only_the_sure_ones() -> None:
    answer = answer_with("the second one")
    assert answer.status == "applied"
    assert cuts_of(answer) == SURE_CUTS
    assert answer.summary.startswith("Removed 4 filler words (er, uh, um). New length 0:12.")
    assert all(op.why.decided_by == "rule:filler_list" for op in answer.ops)  # type: ignore[union-attr]


def test_all_of_them() -> None:
    answer = answer_with("the first one")
    assert cuts_of(answer) == ALL_CUTS
    assert answer.summary.startswith("Removed 6 filler words (er, like, uh, um, you know).")
    decided = {op.src_ms: op.why.decided_by for op in answer.ops}  # type: ignore[union-attr]
    assert decided[(6600, 6900)] == "decider.yes_no+answer"
    assert decided[(0, 400)] == "rule:filler_list"


def test_answering_does_not_call_the_decider_again() -> None:
    decider = CountingDecider()
    answer_with("the first one", decider)
    assert len(decider.many_calls) == 1


def test_remove_fillers_is_one_undo_step() -> None:
    deps = deps_with(CountingDecider())
    _, asked = say(SAY, deps=deps)
    _, done = say("the first one", asked, deps)
    assert len(done.history.groups) == 1
    assert timeline_hash(timeline_of(undo(done.history))) == timeline_hash(timeline_of(History()))


# ---------------- skipped and reported ----------------
def test_a_filler_shorter_than_a_frame_is_kept_and_reported() -> None:
    answer = answer_with("the second one")
    assert (11500, 11510) not in cuts_of(answer)
    assert "FILLER_TOO_SHORT" in codes(answer)
    assert "Kept 'er' at 0:11: it is shorter than one frame." in answer.summary


def test_a_filler_touching_a_bleeped_word_is_kept_and_reported() -> None:
    state = state_of(history_of([bleep(DAMN)]))
    deps = deps_with(CountingDecider())
    _, asked = say(SAY, state, deps)
    answer, done = say("the first one", asked, deps)
    assert (10600, 10900) not in cuts_of(answer)
    warning = next(w for w in answer.warnings if w.code == "FILLER_NEXT_TO_BLEEP")
    assert warning.word_ids == [wid(UH_BLEEP)]
    assert warning.group_id == done.history.groups[-1].group_id
    assert "Kept 'uh' at 0:10: it touches a bleeped word." in answer.summary
    after = timeline_of(done.history)
    assert source_to_output(10600, after)  # the 'uh' still plays
    damn = next(e for e in after.audio_effects if e.kind == "bleep")
    assert [(s.out_out_frame - s.out_in_frame) for s in damn.out_spans] == [15]  # whole word


def test_a_bleep_that_was_undone_blocks_nothing() -> None:
    state = state_of(undo(history_of([bleep(DAMN)])))
    answer, _ = say(SAY, state, deps_with(CountingDecider(verdict=False)))
    assert (10600, 10900) in cuts_of(answer)
    assert "FILLER_NEXT_TO_BLEEP" not in codes(answer)


def test_a_gap_between_a_filler_and_a_bleep_means_it_is_cut() -> None:
    state = state_of(history_of([bleep(YOU)]))  # 'Er,' ends 0.6 s before 'you'
    answer, _ = say(SAY, state, deps_with(CountingDecider(verdict=False)))
    assert (9000, 9300) in cuts_of(answer)


def test_a_bleeped_ambiguous_phrase_is_not_sent_to_the_decider() -> None:
    decider = CountingDecider()
    say(SAY, state_of(history_of([bleep(YOU, YOU + 1)])), deps_with(decider))
    assert [item_id for item_id, _ in decider.many_calls[0]] == [wid(LIKE_TEA), wid(LIKE_FILLER)]


# ---------------- edges and scope ----------------
def test_cut_edges_sit_on_frames_and_never_clip_another_word() -> None:
    answer = answer_with("the first one")
    filler_ids = {wid(n) for n in (1, 7, 10, 12, 13, 14, 15)}
    for start, end in cuts_of(answer):
        assert (snap_ms(start, Fraction(30)), snap_ms(end, Fraction(30))) == (start, end)
        for word in VIEW.words:
            if word.word_id not in filler_ids:
                assert not (word.start_ms < end and start < word.end_ms), word.text


def test_fillers_in_parts_already_cut_are_ignored() -> None:
    answer, _ = say(SAY, state_of(history_of([cut(0, 1600)])))
    assert answer.question is not None
    assert "I found 3 um/uh/er" in answer.question.question


def test_nothing_left_is_nothing_to_target() -> None:
    deps = deps_with(CountingDecider(verdict=False))
    _, done = say(SAY, deps=deps)
    answer, _ = say(SAY, done, deps)
    assert (answer.status, answer.code) == ("rejected", "NOTHING_TO_TARGET")
    assert "no filler words left" in answer.summary


def test_a_vague_target_means_the_whole_video() -> None:
    """Live Groq sends `vague: 'the filler words'` (tests/fixtures/parses)."""
    for target in (VagueTarget(hint="the filler words"), WholeVideo()):
        intent = Intent(op="remove_fillers", target=target)
        answer, _ = say(SAY, deps=deps_with(CountingDecider(verdict=False), {SAY: intent}))
        assert answer.status == "applied"


@pytest.mark.parametrize("phrase", ["the first 5 seconds"])
def test_fillers_in_one_part_only_is_unsupported(phrase: str) -> None:
    intent = Intent(op="remove_fillers", target=TimeTarget(time_text=phrase))
    decider = CountingDecider()
    answer, _ = say(SAY, deps=deps_with(decider, {SAY: intent}))
    assert (answer.status, answer.code) == ("rejected", "UNSUPPORTED")
    assert decider.many_calls == []  # refused before any model call
