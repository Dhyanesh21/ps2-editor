"""The Phase 3 gate (M3, M4, M7, A1b): a session through apply_instruction with the mock LLM.

Same shape as the brief's worked example, scaled to the 60 s fake transcript (word 'pricing' x3):
a caption, a cut that hides it, a 2x range, then "cut the part about pricing" which asks which of
three, answered by "the second one". Parses come from tests/fixtures/parses/*.json, so no key is
needed. Times are CURRENT time.
"""

from pathlib import Path

from app.decider import MockDecider
from app.engine.apply import Deps, SessionState, apply_instruction
from app.engine.hashing import timeline_hash
from app.engine.history import History
from app.engine.models import Answer
from app.parser.llm import MockParser
from app.parser.router import route
from app.parser.timeexpr import parse
from tests.fixtures.fake_transcript import (
    VIEW,
    caption,
    cut,
    history_of,
    source,
    speed,
    timeline_of,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "parses"
DEPS = Deps(route=route, parser=MockParser(FIXTURES), decider=MockDecider(), parse_time=parse)


def say(state: SessionState, text: str) -> tuple[Answer, SessionState]:
    return apply_instruction(state, text, DEPS)


def test_apply_worked_example() -> None:
    state = SessionState(
        source=source(),
        transcript_sha256=VIEW.sha256,
        view=VIEW,
        history=History(),
        pending=None,
    )

    # 1. a caption
    answer, state = say(state, "Add a caption saying Welcome! at 0:05")
    assert answer.status == "applied"
    assert answer.summary == "Added caption 'Welcome!' at 0:00 (current time)."
    assert answer.time_policy == "current_output"

    # 2. cutting its words hides it, and the user is told
    answer, state = say(state, "Cut the first 10 seconds")
    assert answer.status == "applied"
    assert answer.summary == (
        "Cut 0:00-0:10 (current time). New length 0:50. "
        "Caption 'Welcome!' removed: its words were cut."
    )
    assert [w.code for w in answer.warnings] == ["CAPTION_HIDDEN"]

    # 3. a range in CURRENT time: 0:20-0:30 now is original 0:30-0:40
    answer, state = say(state, "Speed up 0:20 to 0:30 by 2x")
    assert answer.summary == "Sped up 0:20-0:30 to 2x (current time). New length 0:45."

    # 4. 'pricing' is said three times: ask, change nothing
    groups_before = state.history.groups
    answer, state = say(state, "Cut the part about pricing")
    assert answer.status == "needs_clarification"
    assert answer.question is not None
    assert [o.option_id for o in answer.question.options] == [
        "o_w_0006_w_0010",
        "o_w_0016_w_0020",
        "o_w_0031_w_0035",
    ]
    assert all("pricing" in o.label for o in answer.question.options)
    assert state.history.groups == groups_before

    # 5. "the second one" cuts the second pricing sentence under the original instruction
    answer, state = say(state, "the second one")
    assert answer.status == "applied"
    assert answer.summary == "Cut 0:12-0:19 (current time). New length 0:38."
    assert [g.instruction for g in state.history.groups][-1] == "Cut the part about pricing"
    assert [g.group_id for g in state.history.groups] == ["g_0001", "g_0002", "g_0003", "g_0004"]
    assert state.pending is None

    # 6. the hash is the hash of a direct replay of the same edits built by hand
    by_hand = history_of(
        [caption(1, 1, 5, "Welcome!")],
        [cut(0, 10_000)],
        [speed(30_000, 40_000, 2)],
        [cut(22_500, 29_500)],
    )
    assert answer.timeline_hash == timeline_hash(timeline_of(by_hand))
    assert answer.timeline_hash == timeline_hash(timeline_of(state.history))

    # 7. undo takes the last cut off again, and the hash goes back to step 3's
    undone, state = say(state, "undo")
    assert undone.summary == "Undid: Cut the part about pricing."
    assert undone.timeline_hash == timeline_hash(
        timeline_of(
            history_of([caption(1, 1, 5, "Welcome!")], [cut(0, 10_000)], [speed(30_000, 40_000, 2)])
        )
    )
