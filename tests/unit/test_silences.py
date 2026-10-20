"""Silence shortening with protected pauses (A3b, D11, D12), both orders.

On tests/fixtures/fillers.py (30 fps). A pause is a gap in the CURRENT edit between two words
that still play. Shortening keeps 125 ms on each side, so 250 ms is left (to the nearest frame).
Pauses there:
  after 'everyone.'  1.5-4.5 s  (3.0 s)
  after 'fast.'      7.5-9.0 s  (1.5 s)
  after 'Er,'        9.3-9.9 s  (0.6 s)   cutting 'Er,' joins it to the one before: 2.1 s
A protected pause is skipped by later shortening. Protecting a pause that was ALREADY shortened
only protects it from now on (it never un-cuts): the answer says so and how to get it back.
"""

from fractions import Fraction

from app.decider import MockDecider
from app.engine.apply import Deps, SessionState, apply_instruction
from app.engine.hashing import timeline_hash
from app.engine.history import History, restore, undo
from app.engine.models import (
    Answer,
    Intent,
    OpCut,
    OpProtect,
    ParseContext,
    ParseResult,
    Timeline,
    TimeTarget,
    VagueTarget,
    WordsTarget,
)
from app.engine.resolver import snap_ms
from app.engine.timemap import source_to_output
from app.parser.timeexpr import parse
from tests.fixtures.fake_transcript import cut
from tests.fixtures.fillers import VIEW, history_of, source, timeline_of

FRAME_MS = 1000 / 30
SHORTEN_1 = "Shorten silences longer than 1 second"
SHORTEN_2 = "Shorten silences longer than 2 seconds"
INTENTS = {
    "Shorten the silences": Intent(op="remove_silences"),
    SHORTEN_1: Intent(op="remove_silences", min_silence_s=1),
    SHORTEN_2: Intent(op="remove_silences", min_silence_s=2),
    "Shorten silences longer than 5 seconds": Intent(op="remove_silences", min_silence_s=5),
    "Shorten silences longer than a quarter second": Intent(
        op="remove_silences", min_silence_s=0.25
    ),
    "Shorten the silences in the first 5 seconds": Intent(
        op="remove_silences", target=TimeTarget(time_text="the first 5 seconds")
    ),
    "Remove the dead air": Intent(op="remove_silences", target=VagueTarget(hint="the dead air")),
    "Keep the pause after everyone": Intent(
        op="protect_pause", target=WordsTarget(quote="everyone")
    ),
    "Keep the pause after fast": Intent(op="protect_pause", target=WordsTarget(quote="fast")),
    "Keep the pause after I": Intent(op="protect_pause", target=WordsTarget(quote="I")),
    "Keep the pause at 0:08": Intent(op="protect_pause", target=TimeTarget(time_text="at 0:08")),
    "Keep the pause at 8 seconds": Intent(
        op="protect_pause",
        target=TimeTarget(time_text="8 seconds"),  # the model dropped "at"
    ),
}


class NoParser:
    def parse(self, instruction: str, context: ParseContext) -> ParseResult:
        raise AssertionError(f"the LLM parser should not be asked about {instruction!r}")


DEPS = Deps(
    route=lambda text: ParseResult(intents=[INTENTS[text]]) if text in INTENTS else None,
    parser=NoParser(),
    decider=MockDecider(),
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


def say(text: str, state: SessionState | None = None) -> tuple[Answer, SessionState]:
    return apply_instruction(state or state_of(), text, DEPS)


def steps(*texts: str) -> tuple[Answer, SessionState]:
    state = state_of()
    answer: Answer | None = None
    for text in texts:
        answer, state = say(text, state)
        assert answer.status == "applied", (text, answer.summary)
    assert answer is not None
    return answer, state


def cuts_of(answer: Answer) -> list[tuple[int, int]]:
    return sorted(op.src_ms for op in answer.ops if isinstance(op, OpCut))


def gap_after(timeline: Timeline, end_ms: int, next_start_ms: int) -> int:
    """Output ms between a word that ends at `end_ms` and the next word, both still playing."""
    ended = source_to_output(end_ms - 1, timeline)[0] + 1
    return source_to_output(next_start_ms, timeline)[0] - ended


def near_250(gap: int) -> bool:
    return abs(gap - 250) <= FRAME_MS


# ---------------- shortening ----------------
def test_a_pause_over_n_is_shortened_to_250_ms() -> None:
    answer, state = say(SHORTEN_2)
    assert answer.status == "applied"
    assert cuts_of(answer) == [(1633, 4367)]  # 1625 and 4375 snapped to frames
    after = timeline_of(state.history)
    assert near_250(gap_after(after, 1500, 4500))
    assert gap_after(after, 7500, 9000) == 1500  # under 2 s: untouched
    assert answer.summary == (
        "Shortened the 3 s pause after 'everyone' to 250 ms. New length 0:10."
    )


def test_cut_edges_sit_on_frames() -> None:
    answer, _ = say(SHORTEN_1)
    for start, end in cuts_of(answer):
        assert (snap_ms(start, Fraction(30)), snap_ms(end, Fraction(30))) == (start, end)


def test_with_no_n_said_pauses_over_1_s_are_shortened() -> None:
    answer, state = say("Shorten the silences")
    assert cuts_of(answer) == [(1633, 4367), (7633, 8867)]
    assert answer.summary.startswith("Shortened 2 pauses to 250 ms.")
    assert gap_after(timeline_of(state.history), 9300, 9900) == 600  # 0.6 s stays


def test_a_vague_target_means_the_whole_video() -> None:
    answer, _ = say("Remove the dead air")
    assert answer.status == "applied"


def test_silences_in_one_part_only_is_unsupported() -> None:
    answer, _ = say("Shorten the silences in the first 5 seconds")
    assert (answer.status, answer.code) == ("rejected", "UNSUPPORTED")


def test_n_of_250_ms_or_less_is_refused() -> None:
    answer, _ = say("Shorten silences longer than a quarter second")
    assert (answer.status, answer.code) == ("rejected", "UNSUPPORTED")
    assert "250 ms" in answer.summary


def test_no_pause_over_n_is_nothing_to_target() -> None:
    answer, _ = say("Shorten silences longer than 5 seconds")
    assert (answer.status, answer.code) == ("rejected", "NOTHING_TO_TARGET")
    assert "No pause is longer than 5 s" in answer.summary


def test_shortening_twice_finds_nothing_the_second_time() -> None:
    _, state = say(SHORTEN_1)
    answer, _ = say(SHORTEN_1, state)
    assert (answer.status, answer.code) == ("rejected", "NOTHING_TO_TARGET")


def test_shortening_is_one_undo_step() -> None:
    _, state = say(SHORTEN_1)
    assert len(state.history.groups) == 1
    assert timeline_hash(timeline_of(undo(state.history))) == timeline_hash(timeline_of(History()))


def test_a_pause_joined_by_a_cut_filler_is_one_pause() -> None:
    """'Er,' cut: 1.5 s + 0.6 s play as one 2.1 s pause, so 'over 2 s' now finds it."""
    state = state_of(history_of([cut(9000, 9300)]))
    answer, after = say(SHORTEN_2, state)
    assert answer.summary.startswith("Shortened 2 pauses to 250 ms.")
    assert near_250(gap_after(timeline_of(after.history), 7500, 9900))


# ---------------- protecting ----------------
def test_keep_the_pause_after_words_protects_the_original_gap() -> None:
    answer, state = say("Keep the pause after everyone")
    assert answer.status == "applied"
    assert [op.src_ms for op in answer.ops if isinstance(op, OpProtect)] == [(1500, 4500)]
    assert answer.summary == "Protected the 3 s pause after 'everyone'."
    # a protect changes nothing on output (replay ignores it on purpose); only applied_groups
    # gains its group id, so the hash moves but the segments and length do not
    after, before = timeline_of(state.history), timeline_of(History())
    assert (after.segments, after.duration) == (before.segments, before.duration)


def test_keep_the_pause_at_a_moment() -> None:
    answer, _ = say("Keep the pause at 0:08")
    assert [op.src_ms for op in answer.ops if isinstance(op, OpProtect)] == [(7500, 9000)]


def test_keep_the_pause_at_a_bare_duration_is_that_moment() -> None:
    answer, _ = say("Keep the pause at 8 seconds")
    assert [op.src_ms for op in answer.ops if isinstance(op, OpProtect)] == [(7500, 9000)]


def test_no_pause_after_the_words_is_nothing_to_target() -> None:
    answer, _ = say("Keep the pause after I")  # 'I' is followed at once by 'like'
    assert (answer.status, answer.code) == ("rejected", "NOTHING_TO_TARGET")
    assert "no pause after 'I'" in answer.summary


# ---------------- both orders ----------------
def test_protect_then_shorten_keeps_the_protected_pause() -> None:
    answer, state = steps("Keep the pause after everyone", SHORTEN_1)
    assert cuts_of(answer) == [(7633, 8867)]  # only the 1.5 s one
    after = timeline_of(state.history)
    assert gap_after(after, 1500, 4500) == 3000
    assert near_250(gap_after(after, 7500, 9000))
    warning = next(w for w in answer.warnings if w.code == "PAUSE_PROTECTED")
    assert warning.message == "Kept the 3 s pause after 'everyone': it is protected."
    assert warning.message in answer.summary


def test_when_every_long_pause_is_protected_nothing_is_cut() -> None:
    _, state = steps("Keep the pause after everyone")
    answer, _ = say(SHORTEN_2, state)
    assert (answer.status, answer.code) == ("rejected", "NOTHING_TO_TARGET")
    assert "protected" in answer.summary


def test_shorten_then_protect_only_protects_from_now_on() -> None:
    answer, state = steps(SHORTEN_1, "Keep the pause after everyone")
    assert near_250(gap_after(timeline_of(state.history), 1500, 4500))  # not un-cut
    warning = next(w for w in answer.warnings if w.code == "PAUSE_ALREADY_SHORTENED")
    assert warning.message == (
        "The 3 s pause after 'everyone' was already shortened by "
        f"'{SHORTEN_1}'. It is protected from now on; restore that edit to get the full "
        "pause back."
    )


def test_restoring_the_shortening_brings_the_pause_back_and_it_then_stays() -> None:
    _, state = steps(SHORTEN_1, "Keep the pause after everyone")
    shortening = state.history.groups[0].group_id
    state = state_of(restore(state.history, shortening))
    assert gap_after(timeline_of(state.history), 1500, 4500) == 3000
    answer, state = say(SHORTEN_1, state)
    assert cuts_of(answer) == [(7633, 8867)]
    assert gap_after(timeline_of(state.history), 1500, 4500) == 3000


def test_switching_an_old_shortening_back_on_cuts_its_pauses_again() -> None:
    """Groups are toggled, never recomputed: an edit made before the protect keeps its cuts."""
    _, state = steps(SHORTEN_1, "Keep the pause after everyone")
    shortening = state.history.groups[0].group_id
    back_on = undo(restore(state.history, shortening))
    assert near_250(gap_after(timeline_of(back_on), 1500, 4500))
