"""Real Groq outputs (gpt-oss-120b, recorded 2026-10-18 by prototypes/record_parses.py) pushed through
the pipeline (M3, M4). No network and no key: the parses are the saved files in
tests/fixtures/parses/, replayed by MockParser.

What this proves that the scripted tests cannot: the REAL model's habits (an extra `vague` target on
"remove the filler words", "1:00" without the word "at", a bleep given a time instead of a quote)
never crash the engine, and each ends in the answer a user should see.
"""

from pathlib import Path

import pytest

from app.decider import MockDecider
from app.engine.apply import Deps, SessionState, apply_instruction
from app.engine.history import History
from app.engine.models import Answer, OpMusic, Provenance
from app.parser.llm import MockParser
from app.parser.router import route
from app.parser.timeexpr import parse
from tests.fixtures.fake_transcript import VIEW, caption, cut, history_of, source

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "parses"
DEPS = Deps(route=route, parser=MockParser(FIXTURES), decider=MockDecider(), parse_time=parse)

# (instruction as recorded, status, code) on the 60 s fake transcript with no earlier edits
RECORDED = [
    ("Cut the first 30 seconds", "applied", None),
    ("Remove the part about pricing", "needs_clarification", None),
    ("Add a caption 'Welcome!' when I say welcome to the channel", "rejected", "NOTHING_TO_TARGET"),
    ("Speed up from 1:00 to 1:30 by 2x", "rejected", "OUT_OF_RANGE"),  # 1:00 is this video's end
    ("Bleep the word 'damn' at 2:14", "rejected", "OUT_OF_RANGE"),  # the model sent the time
    ("Remove the filler words", "rejected", "NOTHING_TO_TARGET"),  # this transcript has none
    ("Remove silences longer than 2 seconds", "rejected", "NOTHING_TO_TARGET"),  # gaps are 0.5 s
    ("Move the part about my old job to the start", "rejected", "NOTHING_TO_TARGET"),  # never said
    ("Undo", "rejected", "NOTHING_TO_UNDO"),
    ("Redo", "rejected", "NOTHING_TO_REDO"),
    ("Make that caption red", "rejected", "NOTHING_TO_TARGET"),  # no caption yet
    ("Remove the boring part", "rejected", "NOTHING_TO_TARGET"),
    ("Write me a poem", "rejected", "NOT_AN_EDIT"),
    # 7.4, Groq's own parses from the live run of sessions/7_4_ambiguity.yaml (2026-10-19)
    ("Make it shorter", "rejected", "NOTHING_TO_TARGET"),  # no pause over 1 s, no um/uh here
    ("Put back what I removed", "rejected", "NOTHING_TO_TARGET"),  # nothing removed yet (group_type
    # "cut" added by hand in 7.5: the live parse had only the hint)
    ("Remove everything after I say thanks", "applied", None),  # 'thanks' is said once
    # written by hand in the shape the prompt asks for: not yet sent to the live model
    ("Cut that caption", "rejected", "NOTHING_TO_TARGET"),  # no caption yet
    ("Make it faster", "needs_clarification", None),  # asks how much (7.5)
    ("Undo the second-to-last cut but keep the music", "rejected", "NOTHING_TO_TARGET"),  # no music
    # 7.6, by hand: nobody was named the guest on this transcript yet, so it says how to
    ("Remove everything the guest says about their favourite animal", "rejected", "UNSUPPORTED"),
    # H3, Groq's own parses from the live run of sessions/hard_03.yaml (2026-10-20): the model
    # dropped "at" ("80 seconds"), and sent no text for "a caption at 5:00". 1:20 and 5:00 are
    # both past this 1:00 video's end, so the answer is the time, never "no time" or "no text"
    ("Add a caption 'Eighty' at 80 seconds", "rejected", "OUT_OF_RANGE"),
    ("Add a caption 'Minute twenty' at a minute twenty", "rejected", "OUT_OF_RANGE"),
    ("Add a caption at 5:00", "rejected", "OUT_OF_RANGE"),
    # H4: the saved (2026-10-18) shape of "Make it bigger"; no caption exists here
    ("Make it bigger", "rejected", "NOTHING_TO_TARGET"),
    # H4, by hand in the shape the prompt now asks for (target null): see test_groq_hard_cases.py
    ("Add background music", "applied", None),
]


def state(history: History | None = None) -> SessionState:
    return SessionState(
        source=source(),
        transcript_sha256=VIEW.sha256,
        view=VIEW,
        history=history or History(),
        pending=None,
    )


def say(text: str, history: History | None = None) -> tuple[Answer, SessionState]:
    return apply_instruction(state(history), text, DEPS)


@pytest.mark.parametrize(("text", "status", "code"), RECORDED)
def test_each_real_parse_ends_in_the_answer_a_user_should_see(
    text: str, status: str, code: str | None
) -> None:
    answer, after = say(text)
    assert (answer.status, answer.code) == (status, code)
    assert answer.summary and answer.time_policy == "current_output"
    if answer.status != "applied":
        assert after.history.groups == ()


def test_real_parse_of_the_first_30_seconds_cuts_exactly_that() -> None:
    answer, _ = say("Cut the first 30 seconds")
    assert [op.src_ms for op in answer.ops] == [(0, 30_000)]  # type: ignore[union-attr]
    assert answer.summary == "Cut 0:00-0:30 (current time). New length 0:30."


def test_real_parse_of_pricing_asks_which_of_three() -> None:
    answer, _ = say("Remove the part about pricing")
    assert answer.question is not None and len(answer.question.options) == 3


def test_real_parse_of_the_multi_part_example_reports_every_part() -> None:
    # The brief's multi-part case. The model wrote "1:00" (not "at 1:00") and speed 10x on the whole video.
    answer, after = say("Cut 0:30-0:40, add a caption 'Hi' at 1:00 and speed up 10x")
    assert answer.status == "rejected"
    assert [(p.status, p.code) for p in answer.parts] == [
        ("ok", None),
        ("failed", "OUT_OF_RANGE"),
        ("failed", "SPEED_OUT_OF_LIMITS"),
    ]
    assert after.history.groups == ()


def test_real_parse_of_restore_finds_the_intro_edit() -> None:
    history = history_of([cut(0, 10_000)])
    history = history.model_copy(
        update={"groups": (history.groups[0].model_copy(update={"instruction": "Cut the intro"}),)}
    )
    answer, after = say("Actually, put the intro back", history)
    assert (answer.status, answer.action) == ("applied", "restore")
    assert not after.history.groups[0].enabled


def test_real_parse_of_make_that_caption_red_styles_the_only_caption() -> None:
    history = history_of([caption(1, 1, 5, "Welcome!")])
    answer, _ = say("Make that caption red", history)
    assert answer.status == "applied"
    assert answer.summary == "Changed the style of caption 'Welcome!'."


def test_every_saved_parse_loads() -> None:
    # MockParser raises ValueError if any file is invalid or an instruction is saved twice
    MockParser(FIXTURES)
    assert len(list(FIXTURES.glob("*.json"))) >= 31


def test_make_it_3x_faster_does_not_crash_and_is_never_silent() -> None:
    # The model read "it" as the whole video. That is a guess; Task 7.4 (references) decides what
    # to do. For now the answer must exist and say what happened.
    answer, _ = say("Make it 3x faster")
    assert answer.summary and answer.status in {"applied", "needs_clarification", "rejected"}


def music_op() -> OpMusic:
    return OpMusic(
        asset_sha256="ef" * 32,
        generated_seed=1,
        placement="whole_video",
        gain_db=-18.0,
        duck_db=-12.0,
        why=Provenance(instruction="add music"),
    )


def test_real_shape_of_undo_the_second_to_last_cut_keeps_the_music() -> None:
    history = history_of([cut(0, 5_000)], [music_op()], [cut(20_000, 25_000)])
    answer, after = say("Undo the second-to-last cut but keep the music", history)
    assert (answer.status, answer.action) == ("applied", "restore")
    assert answer.summary == "Undid: edit 1. The music stays."
    assert [g.enabled for g in after.history.groups] == [False, True, True]


def test_added_music_survives_undoing_the_second_to_last_cut() -> None:
    """[H4] the order of sessions/hard_04.yaml: cut, music, cut, then the targeted undo."""
    now = state()
    for text in ("Remove 0:40-0:45", "Add background music", "Remove 0:10-0:15"):
        answer, now = apply_instruction(now, text, DEPS)
        assert answer.status == "applied", (text, answer.summary)
    answer, after = apply_instruction(now, "Undo the second-to-last cut but keep the music", DEPS)
    assert (answer.status, answer.action) == ("applied", "restore")
    assert answer.summary.endswith("The music stays.")
    assert [g.enabled for g in after.history.groups] == [False, True, True]
    assert any(isinstance(op, OpMusic) for g in after.history.groups if g.enabled for op in g.ops)
