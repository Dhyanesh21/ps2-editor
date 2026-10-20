"""Imperfect-data warnings (O1b, O1d) on the CRAFTED transcript in tests/fixtures/imperfect_transcript.py.

Three findings, read from the transcript's own data (confidence, times, speaker labels), never
from what the user typed: LOW_CONFIDENCE_WORD, OVERLAPPING_SPEECH, POSSIBLE_LABEL_SWAP.
They are warnings only: words, times, labels and every hash stay as they were. The whole scan
comes with the session; an edit's answer repeats only the findings on the words it touches.
"""

from dataclasses import replace

import pytest

from app.decider import MockDecider
from app.engine.apply import Deps, SessionState, apply_instruction
from app.engine.history import History
from app.engine.models import (
    Answer,
    Intent,
    ParseContext,
    ParseResult,
    TranscriptView,
    WordsTarget,
)
from app.jobs.sessions import view_of
from app.media.config import MediaSettings
from app.media.data_warnings import (
    LOW_CONFIDENCE_WORD,
    OVERLAPPING_SPEECH,
    POSSIBLE_LABEL_SWAP,
    DataRules,
    scan,
)
from app.media.stt import map_deepgram
from app.media.transcript import Transcript
from app.parser.router import route
from app.parser.timeexpr import parse
from tests.fixtures.fake_transcript import source
from tests.fixtures.imperfect_transcript import response

DATA_CODES = {LOW_CONFIDENCE_WORD, OVERLAPPING_SPEECH, POSSIBLE_LABEL_SWAP}
RULES = DataRules()  # the defaults: what a session gets with no env overrides


def transcript() -> Transcript:
    return map_deepgram(response())


def ids(*texts: str, after_ms: int = 0) -> list[str]:
    """Word ids by text (first match at or after `after_ms`), so no test hardcodes an id."""
    words = transcript().words
    found = []
    for text in texts:
        found.append(next(w.id for w in words if w.text == text and w.start_ms >= after_ms))
    return found


def found(code: str, rules: DataRules = RULES) -> list[list[str]]:
    return [list(w.word_ids) for w in scan(transcript(), rules) if w.code == code]


# ---------------- O1b: low-confidence words ----------------
def test_a_word_under_the_threshold_is_flagged_and_one_at_or_above_it_is_not() -> None:
    words = transcript().words
    under = [w.id for w in words if w.confidence < RULES.low_confidence]
    assert found(LOW_CONFIDENCE_WORD) == [[i] for i in under]
    assert ids("budget") == under  # the crafted 'budget' is the only one under the default
    at = next(w for w in words if w.confidence == RULES.low_confidence)  # 'for', exactly at it
    above = next(w for w in words if w.text == "Sure.")
    assert above.confidence > RULES.low_confidence
    assert [at.id] not in found(LOW_CONFIDENCE_WORD)
    assert [above.id] not in found(LOW_CONFIDENCE_WORD)


def test_the_threshold_is_configurable_and_a_higher_one_flags_more() -> None:
    strict = DataRules(low_confidence=0.9)
    flagged = {i for (i,) in found(LOW_CONFIDENCE_WORD, strict)}
    expected = {w.id for w in transcript().words if w.confidence < 0.9}
    assert flagged == expected
    assert set(ids("budget", "Sure.", "hardware")) <= flagged
    assert found(LOW_CONFIDENCE_WORD, DataRules(low_confidence=0.0)) == []


def test_the_threshold_comes_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOW_CONFIDENCE_THRESHOLD", "0.75")
    monkeypatch.setenv("LABEL_SWAP_MAX_WORDS", "3")
    monkeypatch.setenv("LABEL_SWAP_MAX_GAP_MS", "400")
    assert MediaSettings().data_rules() == DataRules(
        low_confidence=0.75, swap_max_words=3, swap_max_gap_ms=400
    )


@pytest.mark.parametrize("bad", ["-0.1", "1.5"])
def test_a_threshold_outside_0_to_1_is_refused(monkeypatch: pytest.MonkeyPatch, bad: str) -> None:
    monkeypatch.setenv("LOW_CONFIDENCE_THRESHOLD", bad)
    with pytest.raises(ValueError):
        MediaSettings().data_rules()


def test_the_message_names_the_word_its_score_and_its_original_time() -> None:
    (warning,) = [w for w in scan(transcript(), RULES) if w.code == LOW_CONFIDENCE_WORD]
    assert "'budget'" in warning.message
    assert "0:05.20" in warning.message and "original time" in warning.message
    assert "0.47" in warning.message and "0.50" in warning.message


# ---------------- O1d: overlapping speech ----------------
def test_two_speakers_talking_at_once_is_flagged_with_both_words() -> None:
    assert found(OVERLAPPING_SPEECH) == [ids("travel.", "Really?")]
    (warning,) = [w for w in scan(transcript(), RULES) if w.code == OVERLAPPING_SPEECH]
    assert "speaker_2" in warning.message and "speaker_1" in warning.message
    assert "180 ms" in warning.message


def test_touching_words_of_two_speakers_are_not_an_overlap() -> None:
    year, sure = (w for w in transcript().words if w.text in ("year?", "Sure."))
    assert year.end_ms == sure.start_ms and year.speaker != sure.speaker
    assert all(sure.id not in pair for pair in found(OVERLAPPING_SPEECH))


def test_one_speaker_running_into_their_own_next_word_is_not_reported() -> None:
    yes, really = ids("Yes,", "really.")
    assert all(yes not in pair for pair in found(OVERLAPPING_SPEECH))
    assert (yes, really) not in {(a, b) for a, b, _ in transcript().overlaps}


def test_the_overlap_is_found_before_the_trim_and_nothing_else_changes() -> None:
    t = transcript()
    travel, really = (w for w in t.words if w.text in ("travel.", "Really?"))
    assert travel.end_ms == really.start_ms  # trimmed as before (WORD_TIMING_CLAMPED)
    assert t.warnings == ("WORD_TIMING_CLAMPED",)
    assert t.overlaps == ((travel.id, really.id, 180),)
    assert t.sha256() == Transcript(t.words).sha256()  # overlaps are not part of the identity
    assert t == Transcript(t.words)


# ---------------- O1d: possible speaker-label swaps ----------------
def test_one_word_of_the_other_speaker_in_the_middle_of_a_sentence_is_a_possible_swap() -> None:
    assert ids("hardware") in found(POSSIBLE_LABEL_SWAP)
    assert ids("one") in found(POSSIBLE_LABEL_SWAP)  # between speaker_3's words, not speaker_1's


def test_ordinary_speaker_changes_are_not_swaps() -> None:
    swaps = [i for pair in found(POSSIBLE_LABEL_SWAP) for i in pair]
    sure, really = ids("Sure.", "Really?")
    assert sure not in swaps  # a backchannel between two finished sentences
    assert really not in swaps  # a question after a finished sentence
    assert ids("Thanks")[0] not in swaps  # A -> B, B speaks four words
    assert found(POSSIBLE_LABEL_SWAP) == [ids("hardware"), ids("one")]


def test_an_island_over_the_word_limit_or_the_gap_limit_needs_a_looser_rule() -> None:
    long_island = ids("salaries", "and", "rent", after_ms=15_000)
    far = ids("so", after_ms=18_000)
    assert long_island not in found(POSSIBLE_LABEL_SWAP)
    assert far not in found(POSSIBLE_LABEL_SWAP)
    assert long_island in found(POSSIBLE_LABEL_SWAP, DataRules(swap_max_words=3))
    assert far in found(POSSIBLE_LABEL_SWAP, DataRules(swap_max_gap_ms=1000))


def test_words_with_no_speaker_are_never_called_a_swap() -> None:
    t = transcript()
    unlabelled = Transcript(tuple(replace(w, speaker=None) for w in t.words))
    assert [w for w in scan(unlabelled, RULES) if w.code == POSSIBLE_LABEL_SWAP] == []


# ---------------- deterministic, and warnings only ----------------
def test_the_scan_is_the_same_every_time_and_in_word_order() -> None:
    first, second = scan(transcript(), RULES), scan(transcript(), RULES)
    assert first == second
    assert [w.word_ids[0] for w in first] == sorted(w.word_ids[0] for w in first)


def test_the_session_view_carries_the_scan_and_the_same_transcript() -> None:
    t = transcript()
    view = view_of(t, MediaSettings())
    assert view.sha256 == t.sha256()
    assert [(w.code, list(w.word_ids or [])) for w in view.data_warnings] == [
        (w.code, list(w.word_ids)) for w in scan(t, MediaSettings().data_rules())
    ]
    assert [(w.word_id, w.start_ms, w.end_ms, w.speaker) for w in view.words] == [
        (w.id, w.start_ms, w.end_ms, w.speaker) for w in t.words
    ]
    assert view_of(t, MediaSettings()) == view


# ---------------- in an editing session ----------------
class Scripted:
    def __init__(self, script: dict[str, ParseResult]) -> None:
        self.script = script

    def parse(self, instruction: str, context: ParseContext) -> ParseResult:
        return self.script[instruction]


BLEEP = "Bleep the word budget"
DEPS = Deps(
    route=route,
    parser=Scripted(
        {BLEEP: ParseResult(intents=[Intent(op="bleep", target=WordsTarget(quote="budget"))])}
    ),  # type: ignore[call-arg]
    decider=MockDecider(),
    parse_time=parse,
)


def start(view: TranscriptView | None = None) -> SessionState:
    view = view or view_of(transcript(), MediaSettings())
    return SessionState(
        source=source(), transcript_sha256=view.sha256, view=view, history=History(), pending=None
    )


def data(answer: Answer) -> list[tuple[str, list[str]]]:
    return [(w.code, list(w.word_ids or [])) for w in answer.warnings if w.code in DATA_CODES]


def test_bleeping_a_low_confidence_word_is_applied_with_the_warning_and_no_question() -> None:
    answer, state = apply_instruction(start(), BLEEP, DEPS)
    assert answer.status == "applied" and answer.question is None
    assert data(answer) == [(LOW_CONFIDENCE_WORD, ids("budget"))]
    (warning,) = [w for w in answer.warnings if w.code == LOW_CONFIDENCE_WORD]
    assert warning.group_id == state.history.groups[-1].group_id
    assert "Transcript check" in answer.summary  # one line, the details are in the warnings


def test_an_edit_away_from_the_flagged_words_says_nothing_about_them() -> None:
    state = start()
    _, state = apply_instruction(state, BLEEP, DEPS)
    answer, _ = apply_instruction(state, "Remove 0:00-0:01", DEPS)
    assert answer.status == "applied"
    assert data(answer) == []  # the earlier low-confidence word is not repeated
    assert "Transcript check" not in answer.summary


def test_a_cut_over_an_overlap_and_a_swap_reports_both() -> None:
    answer, _ = apply_instruction(start(), "Cut 0:10-0:12", DEPS)
    assert answer.status == "applied"
    assert sorted(data(answer)) == sorted(
        [(POSSIBLE_LABEL_SWAP, ids("hardware")), (OVERLAPPING_SPEECH, ids("travel.", "Really?"))]
    )


def test_role_assignment_lists_only_the_swaps_that_involve_that_speaker() -> None:
    answer, _ = apply_instruction(start(), "Speaker 1 is the host", DEPS)
    assert answer.status == "applied"
    assert data(answer) == [(POSSIBLE_LABEL_SWAP, ids("hardware"))]  # not the B/C swap
    answer, _ = apply_instruction(start(), "Speaker 3 is the guest", DEPS)
    assert data(answer) == [(POSSIBLE_LABEL_SWAP, ids("one"))]


@pytest.mark.parametrize("instruction", [BLEEP, "Cut 0:10-0:12", "Speaker 1 is the host"])
def test_warnings_never_change_the_timeline_hash(instruction: str) -> None:
    full = start()
    bare = start(full.view.model_copy(update={"data_warnings": ()}))
    with_notes, _ = apply_instruction(full, instruction, DEPS)
    without, _ = apply_instruction(bare, instruction, DEPS)
    assert with_notes.timeline_hash == without.timeline_hash
    assert with_notes.ops == without.ops
    assert data(without) == []
