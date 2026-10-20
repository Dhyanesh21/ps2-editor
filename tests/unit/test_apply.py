"""apply_instruction (M3, A3a, A3e): the whole pipeline on the 60 s fake transcript, 30 fps.

pending check -> router -> parser -> resolver -> validator -> decide -> ONE EditGroup -> summary.
A scripted parser stands in for the LLM so each test controls the Intents.
Times in expectations are CURRENT time unless a test says otherwise.
"""

from collections.abc import Sequence
from dataclasses import replace
from fractions import Fraction

import pytest

from app.decider import MockDecider
from app.engine.apply import Deps, SessionState, apply_instruction, build_context
from app.engine.hashing import timeline_hash
from app.engine.history import History, add_group, undo
from app.engine.models import (
    Answer,
    CaptionRef,
    EditRef,
    Intent,
    MusicRef,
    OpCaption,
    OpCut,
    OpMusic,
    OpSpeed,
    ParseContext,
    ParseResult,
    Provenance,
    Style,
    TimeTarget,
    TopicTarget,
    VagueTarget,
    WholeVideo,
    WordsTarget,
)
from app.engine.validator import LanguageError
from app.media.embed import MockEmbedder, embed_sentences, shortlist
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


class ScriptedParser:
    """Stands in for the LLM: instruction -> the Intents we want, or an error to raise."""

    def __init__(self, script: dict[str, ParseResult | LanguageError]) -> None:
        self.script = script
        self.calls: list[tuple[str, ParseContext]] = []

    def parse(self, instruction: str, context: ParseContext) -> ParseResult:
        self.calls.append((instruction, context))
        found = self.script.get(instruction)
        if found is None:
            raise LanguageError("PARSE_FAILED", "no scripted reading")
        if isinstance(found, LanguageError):
            raise found
        return found


def one(**fields: object) -> ParseResult:
    return ParseResult(intents=[Intent(**fields)])  # type: ignore[arg-type]


def many(*intents: Intent) -> ParseResult:
    return ParseResult(intents=list(intents))


def at(text: str) -> TimeTarget:
    return TimeTarget(time_text=text)


def make_state(history: History | None = None, **kw: object) -> SessionState:
    return SessionState(
        source=source(),
        transcript_sha256=VIEW.sha256,
        view=VIEW,
        history=history if history is not None else History(),
        pending=kw.get("pending"),  # type: ignore[arg-type]
    )


def make_deps(script: dict[str, ParseResult | LanguageError] | None = None) -> Deps:
    return Deps(
        route=route,
        parser=ScriptedParser(script or {}),
        decider=MockDecider(),
        parse_time=parse,
    )


def run(
    instruction: str,
    state: SessionState | None = None,
    script: dict[str, ParseResult | LanguageError] | None = None,
    deps: Deps | None = None,
) -> tuple[Answer, SessionState]:
    return apply_instruction(state or make_state(), instruction, deps or make_deps(script))


def cuts_of(answer: Answer) -> list[tuple[int, int]]:
    return [op.src_ms for op in answer.ops if isinstance(op, OpCut)]


# ---------------- one instruction = one group ----------------
def test_an_applied_edit_adds_exactly_one_group() -> None:
    answer, state = run("Remove 0:10-0:20")
    assert answer.status == "applied"
    assert answer.action == "edit"
    assert cuts_of(answer) == [(10_000, 20_000)]
    assert [g.instruction for g in state.history.groups] == ["Remove 0:10-0:20"]
    assert state.pending is None


def test_every_operation_carries_its_why() -> None:
    answer, _ = run("Remove 0:10-0:20")
    assert all(op.why.instruction == "Remove 0:10-0:20" for op in answer.ops)


def test_a_multi_part_instruction_is_still_one_group() -> None:
    script = {
        "cut then speed": many(
            Intent(op="cut", target=at("0:10-0:20")),
            Intent(op="speed", target=at("0:30-0:40"), factor=2, factor_mode="absolute"),
        )
    }
    answer, state = run("cut then speed", script=script)
    assert answer.status == "applied"
    assert [type(op).__name__ for op in answer.ops] == ["OpCut", "OpSpeed"]
    assert len(state.history.groups) == 1
    assert state.history.groups[0].ops == answer.ops


def test_the_state_you_passed_in_is_not_changed() -> None:
    before = make_state()
    run("Remove 0:10-0:20", before)
    assert before.history.groups == ()


# ---------------- undo / redo / restore / render add no group ----------------
def test_undo_and_redo_switch_the_group_off_and_on() -> None:
    _, state = run("Remove 0:10-0:20")
    answer, state = run("undo", state)
    assert (answer.status, answer.action) == ("applied", "undo")
    assert answer.summary == "Undid: Remove 0:10-0:20."
    assert answer.ops == []
    assert len(state.history.groups) == 1 and not state.history.groups[0].enabled
    answer, state = run("redo", state)
    assert (answer.status, answer.action) == ("applied", "redo")
    assert answer.summary == "Redid: Remove 0:10-0:20."
    assert len(state.history.groups) == 1 and state.history.groups[0].enabled


def test_undo_with_nothing_to_undo_is_rejected_with_the_history_code() -> None:
    answer, state = run("undo")
    assert answer.status == "rejected"
    assert answer.code == "NOTHING_TO_UNDO"
    assert state.history == History()


def test_restore_switches_off_the_group_it_names() -> None:
    _, state = run("Remove 0:10-0:20")
    script = {"put back that": one(op="restore", target=EditRef(hint="that"))}
    answer, state = run("put back that", state, script)
    assert (answer.status, answer.action) == ("applied", "restore")
    assert answer.summary == "Restored: Remove 0:10-0:20."
    assert len(state.history.groups) == 1 and not state.history.groups[0].enabled


def test_put_the_intro_back_restores_the_cut_at_the_beginning() -> None:
    """Brief step 5: no instruction says 'intro'; the cut that took the beginning is meant."""
    history = add_group(History(), "Add a caption 'Hi' at 0:05", [caption(1, 1, 5, "Hi")])
    history = add_group(history, "Cut the first 30 seconds", [cut(0, 30_000)])
    history = add_group(history, "Speed up 0:40 to 0:50 by 2x", [speed(40_000, 50_000, 2)])
    script = {"Actually, put the intro back": one(op="restore", target=EditRef(hint="the intro"))}
    answer, state = run("Actually, put the intro back", make_state(history), script)
    assert (answer.status, answer.action) == ("applied", "restore")
    assert answer.summary == "Restored: Cut the first 30 seconds."
    assert [g.enabled for g in state.history.groups] == [True, False, True]


def brief_history_before_step_5() -> History:
    history = add_group(History(), "Add a caption 'Hi' at 0:05", [caption(1, 1, 5, "Hi")])
    history = add_group(history, "Cut the first 30 seconds", [cut(0, 30_000)])
    return add_group(history, "Speed up 0:40 to 0:50 by 2x", [speed(40_000, 50_000, 2)])


def test_a_restore_with_a_vague_hint_resolves_the_hint_like_an_edit_ref() -> None:
    """The exact parse the live model returned for brief step 5 (Phase 6 run, 2026-10-19).

    A restore can only put back a past edit, so whatever phrase the model files the target
    under, it names one: our code resolves it, the model's choice of kind does not matter.
    """
    text = "Actually, put the intro back"
    script = {text: one(op="restore", target=VagueTarget(hint="the intro"))}
    answer, state = run(text, make_state(brief_history_before_step_5()), script)
    assert (answer.status, answer.action) == ("applied", "restore")
    assert answer.summary == "Restored: Cut the first 30 seconds."
    assert [g.enabled for g in state.history.groups] == [True, False, True]


def test_a_restore_aimed_at_a_time_is_still_refused() -> None:
    text = "put back 0:10"
    script = {text: one(op="restore", target=at("0:10"))}
    answer, state = run(text, make_state(brief_history_before_step_5()), script)
    assert (answer.status, answer.code) == ("rejected", "UNSUPPORTED")
    assert state.history == brief_history_before_step_5()


def test_restore_with_several_edits_asks_which() -> None:
    state = make_state(history_of([cut(0, 5_000)], [cut(20_000, 25_000)]))
    script = {"put back an edit": one(op="restore", target=EditRef(hint="that edit"))}
    answer, after = run("put back an edit", state, script)
    assert answer.status == "needs_clarification"
    assert after.pending is not None and after.history == state.history


def test_render_changes_nothing_and_says_so() -> None:
    state = make_state(history_of([cut(0, 5_000)]))
    answer, after = run("render", state)
    assert (answer.status, answer.action) == ("applied", "render")
    assert answer.summary == "Render requested."
    assert after.history == state.history


def test_undo_mixed_with_other_parts_is_unsupported() -> None:
    script = {"undo and cut": many(Intent(op="undo"), Intent(op="cut", target=at("0:10-0:20")))}
    answer, _ = run("undo and cut", script=script)
    assert answer.status == "rejected" and answer.code == "UNSUPPORTED"


# ---------------- rejected and asking leave the history alone ----------------
def test_a_rejection_leaves_history_equal() -> None:
    state = make_state(history_of([cut(0, 5_000)]))
    answer, after = run(
        "what is the weather",
        state,
        {
            "what is the weather": one(op="not_an_edit", reason="a weather question"),
        },
    )
    assert answer.status == "rejected" and answer.code == "NOT_AN_EDIT"
    assert after.history == state.history


@pytest.mark.parametrize(
    ("script", "code"),
    [
        ({}, "PARSE_FAILED"),
        ({"x": LanguageError("PROVIDER_UNAVAILABLE", "down")}, "PROVIDER_UNAVAILABLE"),
        ({"x": one(op="music", music_source="uploaded")}, "UNSUPPORTED"),
        (
            {"x": one(op="speed", target=WholeVideo(), factor=10, factor_mode="absolute")},
            "SPEED_OUT_OF_LIMITS",
        ),
        ({"x": one(op="cut", target=WholeVideo())}, "WOULD_REMOVE_EVERYTHING"),
        (
            {
                "x": one(
                    op="style_caption", target=CaptionRef(hint="it"), style=Style(size="bigger")
                )
            },
            "NOTHING_TO_TARGET",
        ),
        ({"x": one(op="caption", text="Welcome!", target=at("at 5:00"))}, "OUT_OF_RANGE"),
        ({"x": one(op="cut", target=WordsTarget(quote="unicorn"))}, "NOTHING_TO_TARGET"),
    ],
)
def test_rejections_come_back_as_answers_not_exceptions(
    script: dict[str, ParseResult | LanguageError], code: str
) -> None:
    answer, state = run("x", script=script)
    assert answer.status == "rejected"
    assert answer.code == code
    assert answer.summary and answer.ops == [] and state.history.groups == ()


def test_cut_everything_after_an_earlier_cut_is_still_refused() -> None:
    state = make_state(history_of([cut(0, 30_000)]))
    answer, _ = run("x", state, {"x": one(op="cut", target=at("0:00-0:30"))})
    assert answer.code == "WOULD_REMOVE_EVERYTHING"


# ---------------- multi-part is all or nothing (ADR-0004, A3e) ----------------
def test_one_failing_part_applies_none_and_lists_every_part() -> None:
    script = {
        "three parts": many(
            Intent(op="cut", target=at("0:10-0:20")),
            Intent(op="caption", text="Late", target=at("at 5:00")),
            Intent(op="speed", target=at("0:30-0:40"), factor=2, factor_mode="absolute"),
        )
    }
    answer, state = run("three parts", script=script)
    assert answer.status == "rejected"
    assert answer.code == "OUT_OF_RANGE"
    assert answer.ops == []
    assert [(p.index, p.status, p.code) for p in answer.parts] == [
        (0, "ok", None),
        (1, "failed", "OUT_OF_RANGE"),
        (2, "ok", None),
    ]
    assert "part 2" in answer.summary.lower()
    assert state.history.groups == ()


def test_parts_that_conflict_are_rejected_and_the_later_one_is_named() -> None:
    script = {
        "fight": many(
            Intent(op="cut", target=at("0:10-0:20")),
            Intent(op="speed", target=at("0:15-0:25"), factor=2, factor_mode="absolute"),
        )
    }
    answer, state = run("fight", script=script)
    assert answer.code == "CONFLICTS_WITH_EDIT"
    assert [p.status for p in answer.parts] == ["ok", "failed"]
    assert state.history.groups == ()


def test_parts_that_together_cut_everything_are_rejected() -> None:
    script = {
        "all": many(
            Intent(op="cut", target=at("0:00-0:30")), Intent(op="cut", target=at("0:30-1:00"))
        )
    }
    answer, _ = run("all", script=script)
    assert answer.code == "WOULD_REMOVE_EVERYTHING"
    assert [p.status for p in answer.parts] == ["ok", "failed"]


def test_all_times_in_one_instruction_mean_the_timeline_before_it() -> None:
    script = {
        "two cuts": many(
            Intent(op="cut", target=at("0:10-0:20")), Intent(op="cut", target=at("0:20-0:30"))
        )
    }
    answer, _ = run("two cuts", script=script)
    assert cuts_of(answer) == [(10_000, 20_000), (20_000, 30_000)]  # not shifted by part 1


def test_two_caption_parts_get_two_ids() -> None:
    script = {
        "two captions": many(
            Intent(op="caption", text="One", target=at("at 0:05")),
            Intent(op="caption", text="Two", target=at("at 0:30")),
        )
    }
    answer, state = run("two captions", script=script)
    ids = [op.caption_id for op in answer.ops if isinstance(op, OpCaption)]
    assert ids == ["cap_0001", "cap_0002"]
    assert len(state.history.groups) == 1


def test_a_part_that_needs_a_question_pauses_the_whole_instruction() -> None:
    script = {
        "cut pricing and speed": many(
            Intent(op="cut", target=WordsTarget(quote="pricing")),
            Intent(op="speed", target=at("0:40-0:50"), factor=2, factor_mode="absolute"),
        )
    }
    answer, state = run("cut pricing and speed", script=script)
    assert answer.status == "needs_clarification"
    assert answer.ops == [] and state.history.groups == ()
    assert [p.status for p in answer.parts] == ["asking", "ok"]
    assert state.pending is not None and state.pending.part_index == 0

    answer, state = run("the second one", state, script)
    assert answer.status == "applied"
    assert [type(op).__name__ for op in answer.ops] == ["OpCut", "OpSpeed"]
    assert len(state.history.groups) == 1
    assert state.history.groups[0].instruction == "cut pricing and speed"
    assert cuts_of(answer) == [(24_000, 25_000)]


def test_a_failure_in_another_part_wins_over_a_question() -> None:
    script = {
        "ask and fail": many(
            Intent(op="cut", target=WordsTarget(quote="pricing")),
            Intent(op="cut", target=at("0:00-1:00")),
        )
    }
    answer, state = run("ask and fail", script=script)
    assert answer.status == "rejected"
    assert state.pending is None


# ---------------- pending questions ----------------
PRICING = {"cut the part about pricing": one(op="cut", target=TopicTarget(query="pricing"))}


def ask_pricing() -> tuple[Answer, SessionState]:
    return run("cut the part about pricing", script=PRICING)


def test_a_topic_with_three_hits_asks_and_remembers() -> None:
    answer, state = ask_pricing()
    assert answer.status == "needs_clarification"
    assert answer.question is not None and len(answer.question.options) == 3
    assert answer.summary == answer.question.question
    assert state.pending is not None and state.pending.asked == 1
    assert state.history.groups == ()


def test_the_second_one_applies_the_second_hit_under_the_original_instruction() -> None:
    _, state = ask_pricing()
    answer, state = run("the second one", state, PRICING)
    assert answer.status == "applied"
    assert cuts_of(answer) == [(22_500, 29_500)]  # sentence 4: 'the pricing for teams scales'
    assert [g.instruction for g in state.history.groups] == ["cut the part about pricing"]
    assert state.pending is None
    assert "decider" in (answer.ops[0].why.decided_by or "") or "answer" in (
        answer.ops[0].why.decided_by or ""
    )


def test_a_parser_is_not_asked_again_for_an_answer() -> None:
    deps = make_deps(PRICING)
    _, state = apply_instruction(make_state(), "cut the part about pricing", deps)
    apply_instruction(state, "the second one", deps)
    assert [c[0] for c in deps.parser.calls] == ["cut the part about pricing"]  # type: ignore[attr-defined]


def test_an_answer_with_no_question_pending_is_a_new_instruction() -> None:
    answer, _ = run("the second one")
    assert answer.status == "rejected" and answer.code == "PARSE_FAILED"


def test_a_stale_question_is_dropped() -> None:
    _, state = ask_pricing()
    moved = make_state(history_of([cut(0, 5_000)]), pending=state.pending)
    answer, after = run("Remove 0:10-0:20", moved)
    assert answer.status == "applied"  # read as a new instruction, not as an answer
    assert after.pending is None


def test_an_answer_that_matches_nothing_asks_once_more() -> None:
    _, state = ask_pricing()
    answer, state = run("hmm not sure", state, PRICING)
    assert answer.status == "needs_clarification"
    assert state.pending is not None and state.pending.asked == 2


def test_two_misses_give_up_and_clear_the_question() -> None:
    _, state = ask_pricing()
    _, state = run("hmm not sure", state, PRICING)
    answer, state = run("still no idea", state, PRICING)
    assert answer.status == "rejected" and answer.code == "ANSWER_NOT_UNDERSTOOD"
    assert state.pending is None and state.history.groups == ()


def test_a_command_typed_while_a_question_waits_is_not_taken_as_an_answer() -> None:
    _, state = ask_pricing()
    answer, state = run("render", state, PRICING)
    assert answer.action == "render"
    assert state.pending is None


def test_an_answer_by_time_picks_by_current_time() -> None:
    _, state = ask_pricing()
    # topic options are labelled with the current time the sentence starts: 0:07, 0:22, 0:45
    answer, _ = run("the one at 0:45", state, PRICING)
    assert answer.status == "applied"
    assert cuts_of(answer) == [(45_000, 52_000)]


# ---------------- topics found by meaning ----------------
def test_a_topic_with_no_matching_word_is_ranked_by_the_decider_and_asks() -> None:
    script = {"cut the part about price": one(op="cut", target=TopicTarget(query="price"))}
    answer, state = run("cut the part about price", script=script)
    # 'price' is not said, so the decider ranks sentences: the three 'pricing' ones and 'cost'
    assert answer.status == "needs_clarification"
    assert answer.question is not None and len(answer.question.options) == 4
    assert state.history.groups == ()
    answer, state = run("the third one", state, script)
    assert answer.status == "applied"
    assert cuts_of(answer) == [(30_000, 37_000)]  # 'cost is lower than rivals'
    assert answer.ops[0].why.decided_by == "answer=o_w_0021_w_0025"  # the user's pick is recorded


class NoScoreDecider(MockDecider):
    def score(self, query: str, candidates: Sequence[tuple[str, str]]) -> dict[str, float]:
        raise AssertionError("embeddings are stored: the decider must not be asked to score")


def embed_deps(script: dict[str, ParseResult | LanguageError]) -> Deps:
    current = [(s.sentence_id, s.text) for s in VIEW.sentences]
    document = embed_sentences(MockEmbedder(), current)
    return replace(
        make_deps(script),
        decider=NoScoreDecider(),
        topic_scores=lambda query: shortlist(MockEmbedder(), document, query, current),
    )


def test_pricing_asks_with_cost_before_cutting() -> None:
    deps = embed_deps(PRICING)
    answer, state = run("cut the part about pricing", deps=deps)
    # the word 'pricing' (x3) and, by meaning, 'cost is lower than rivals': shown, nothing cut
    assert answer.status == "needs_clarification"
    assert answer.question is not None
    assert {o.option_id for o in answer.question.options} == {
        "o_w_0006_w_0010",
        "o_w_0016_w_0020",
        "o_w_0021_w_0025",
        "o_w_0031_w_0035",
    }
    assert state.history.groups == ()
    labels = {o.option_id: o.label for o in answer.question.options}
    answer, state = run(f"the one at {labels['o_w_0021_w_0025'].split()[0]}", state, deps=deps)
    assert answer.status == "applied"
    assert cuts_of(answer) == [(30_000, 37_000)]
    assert len(state.history.groups) == 1


# ---------------- repeat protection (A3a) ----------------
def test_the_same_cut_sent_twice_asks_before_cutting_again() -> None:
    _, state = run("Remove 0:30-0:40")
    answer, state = run("Remove 0:30-0:40", state)
    assert answer.status == "needs_clarification"
    assert answer.ops == [] and len(state.history.groups) == 1
    assert answer.question is not None
    assert [o.option_id for o in answer.question.options] == ["yes", "no"]
    assert "0:40-0:50" in answer.question.question


def test_yes_cuts_again_and_no_leaves_it() -> None:
    _, state = run("Remove 0:30-0:40")
    _, asked = run("Remove 0:30-0:40", state)
    answer, after = run("yes", asked)
    assert answer.status == "applied" and cuts_of(answer) == [(40_000, 50_000)]
    assert len(after.history.groups) == 2
    answer, after = run("no", asked)
    assert answer.status == "rejected" and answer.code == "CANCELLED"
    assert len(after.history.groups) == 1 and after.pending is None


def test_the_same_original_time_twice_is_a_conflict_not_a_question() -> None:
    script = {"cut 0:30-0:40 in the original": one(op="cut", target=at("0:30-0:40"))}
    deps = make_deps(script)
    _, state = apply_instruction(make_state(), "cut 0:30-0:40 in the original", deps)
    answer, _ = apply_instruction(state, "cut 0:30-0:40 in the original", deps)
    assert answer.status == "rejected" and answer.code == "CONFLICTS_WITH_EDIT"


# ---------------- time policy ----------------
@pytest.mark.parametrize("instruction", ["Remove 0:10-0:20", "x"])
def test_every_answer_states_its_time_policy(instruction: str) -> None:
    answer, _ = run(instruction)
    assert answer.time_policy == "current_output"


def test_the_original_is_used_only_when_the_user_says_so() -> None:
    state = make_state(history_of([cut(0, 10_000)]))
    script = {"cut 0:30-0:40 in the original": one(op="cut", target=at("0:30-0:40"))}
    answer, _ = run("cut 0:30-0:40 in the original", state, script)
    assert answer.time_policy == "original"
    assert cuts_of(answer) == [(30_000, 40_000)]
    assert answer.summary == "Cut 0:30-0:40 (original time). New length 0:40."
    answer, _ = run("Remove 0:30-0:40", state)
    assert answer.time_policy == "current_output"
    assert cuts_of(answer) == [(40_000, 50_000)]


def test_original_in_an_instruction_with_two_times_covers_both_and_the_answer_says_so() -> None:
    """ADR-0009: one basis per instruction. 'original' anywhere means every time in it."""
    state = make_state(history_of([cut(0, 10_000)]))
    text = "Cut 0:10-0:20 of the original and speed up 0:30-0:40 by 2x"
    script = {
        text: many(
            Intent(op="cut", target=at("0:10-0:20")),
            Intent(op="speed", target=at("0:30-0:40"), factor=2, factor_mode="absolute"),
        )
    }
    answer, _ = run(text, state, script)
    assert answer.status == "applied" and answer.time_policy == "original"
    assert cuts_of(answer) == [(10_000, 20_000)]  # original time, not shifted by the 0-10 s cut
    assert [w.code for w in answer.warnings] == ["TIME_BASIS_SHARED"]
    assert answer.summary.endswith("'original' applies to all 2 times in this instruction.")


def test_one_time_in_the_original_has_no_basis_warning() -> None:
    state = make_state(history_of([cut(0, 10_000)]))
    script = {"cut 0:30-0:40 in the original": one(op="cut", target=at("0:30-0:40"))}
    answer, _ = run("cut 0:30-0:40 in the original", state, script)
    assert answer.warnings == []


def test_two_times_in_current_time_have_no_basis_warning() -> None:
    text = "cut 0:10-0:20 and 0:30-0:40"
    script = {
        text: many(
            Intent(op="cut", target=at("0:10-0:20")), Intent(op="cut", target=at("0:30-0:40"))
        )
    }
    answer, _ = run(text, script=script)
    assert answer.time_policy == "current_output" and answer.warnings == []


def test_a_question_and_a_rejection_state_the_policy_too() -> None:
    asked, _ = ask_pricing()
    assert asked.time_policy == "current_output"
    rejected, _ = run("cut 5:00-6:00 in the original")
    assert rejected.status == "rejected" and rejected.time_policy == "original"


# ---------------- summaries come from templates ----------------
def summary_of(
    instruction: str,
    script: dict[str, ParseResult | LanguageError] | None = None,
    state: SessionState | None = None,
) -> str:
    return run(instruction, state, script)[0].summary


def test_summary_one_cut() -> None:
    assert summary_of("Remove 0:00-0:30") == "Cut 0:00-0:30 (current time). New length 0:30."


def test_summary_several_cuts() -> None:
    script = {
        "two": many(
            Intent(op="cut", target=at("0:10-0:20")), Intent(op="cut", target=at("0:40-0:50"))
        )
    }
    assert summary_of("two", script) == "Cut 2 parts (current time). New length 0:40."


def test_summary_a_cut_over_an_earlier_cut_is_one_range_in_current_time() -> None:
    state = make_state(history_of([cut(10_000, 20_000)]))
    # current 0:05-0:25 covers original 5-10 and 20-35: two pieces, one contiguous current range
    assert summary_of("Remove 0:05-0:25", state=state) == (
        "Cut 0:05-0:25 (current time). New length 0:30."
    )


def test_summary_speed() -> None:
    script = {"s": one(op="speed", target=at("0:20-0:30"), factor=2, factor_mode="absolute")}
    assert summary_of("s", script) == "Sped up 0:20-0:30 to 2x (current time). New length 0:55."


def test_summary_speed_fraction() -> None:
    script = {"s": one(op="speed", target=at("0:20-0:30"), factor=1.5, factor_mode="absolute")}
    assert summary_of("s", script).startswith("Sped up 0:20-0:30 to 1.5x (current time).")


def test_summary_mute() -> None:
    assert summary_of("mute 0:09 to 0:13") == "Muted 0:09-0:13 (current time)."


def test_summary_caption() -> None:
    script = {"c": one(op="caption", text="Welcome!", target=at("at 0:05"))}
    assert summary_of("c", script) == "Added caption 'Welcome!' at 0:00 (current time)."


def test_summary_style() -> None:
    state = make_state(history_of([caption(1, 1, 5, "Welcome!")]))
    script = {
        "s": one(op="style_caption", target=CaptionRef(hint="it"), style=Style(size="bigger"))
    }
    assert summary_of("s", script, state) == "Changed the style of caption 'Welcome!'."


def test_summary_of_a_multi_part_edit_lists_each_kind_then_the_length() -> None:
    script = {
        "both": many(
            Intent(op="cut", target=at("0:10-0:20")),
            Intent(op="speed", target=at("0:30-0:40"), factor=2, factor_mode="absolute"),
        )
    }
    assert summary_of("both", script) == (
        "Cut 0:10-0:20 (current time). Sped up 0:30-0:40 to 2x (current time). New length 0:45."
    )


# ---------------- captions hidden by a cut are reported ----------------
def test_cutting_a_captions_words_says_so_exactly() -> None:
    state = make_state(history_of([caption(1, 1, 5, "Welcome!")]))
    answer, _ = run("Remove 0:00-0:10", state)
    messages = [w.message for w in answer.warnings if w.code == "CAPTION_HIDDEN"]
    assert messages == ["Caption 'Welcome!' removed: its words were cut."]
    assert answer.summary.endswith("Caption 'Welcome!' removed: its words were cut.")
    assert answer.warnings[0].group_id == "g_0002"


def test_a_cut_that_leaves_the_captions_words_adds_no_warning() -> None:
    state = make_state(history_of([caption(1, 1, 5, "Welcome!")]))
    answer, _ = run("Remove 0:30-0:40", state)
    assert not [w for w in answer.warnings if w.code == "CAPTION_HIDDEN"]


# ---------------- determinism ----------------
def test_same_state_and_instruction_give_the_same_answer_and_hash() -> None:
    first = run("Remove 0:00-0:30")
    second = run("Remove 0:00-0:30")
    assert first[0] == second[0]
    assert first[1].history == second[1].history


def test_the_hash_is_the_hash_of_a_replay_of_the_same_edit_built_by_hand() -> None:
    answer, _ = run("Remove 0:00-0:30")
    by_hand = timeline_of(history_of([cut(0, 30_000)]))
    assert answer.timeline_hash == timeline_hash(by_hand)


def test_the_hash_of_a_speed_edit_matches_a_hand_built_replay() -> None:
    script = {"s": one(op="speed", target=at("0:20-0:30"), factor=3, factor_mode="relative")}
    answer, _ = run("s", script=script)
    assert [(o.num, o.den) for o in answer.ops if isinstance(o, OpSpeed)] == [(3, 1)]
    assert answer.timeline_hash == timeline_hash(
        timeline_of(history_of([speed(20_000, 30_000, 3)]))
    )


def test_the_answers_hash_is_the_hash_of_the_state_it_returns() -> None:
    answer, state = run("Remove 0:00-0:30")
    assert answer.timeline_hash == timeline_hash(timeline_of(state.history))
    _, undone = run("undo", state)
    assert timeline_hash(timeline_of(undone.history)) == timeline_hash(timeline_of(History()))


# ---------------- what the LLM may see ----------------
def test_the_parse_context_has_ids_text_and_the_length_only() -> None:
    history = add_group(History(), "Welcome caption", [caption(1, 1, 5, "Welcome!")])
    history = add_group(history, "Remove 0:00-0:10", [cut(0, 10_000)])
    history = undo(history)
    state = make_state(history)
    context = build_context(state, timeline_of(history))
    assert context.duration_ms == 60_000
    assert [(c.caption_id, c.text) for c in context.captions] == [("cap_0001", "Welcome!")]
    assert [(g.group_id, g.instruction, g.enabled) for g in context.groups] == [
        ("g_0001", "Welcome caption", True),
        ("g_0002", "Remove 0:00-0:10", False),
    ]
    assert context.speakers == ["speaker_1"]


def test_the_parser_gets_the_context_of_the_current_timeline() -> None:
    deps = make_deps({"x": one(op="not_an_edit")})
    state = make_state(history_of([cut(0, 10_000)]))
    apply_instruction(state, "x", deps)
    assert deps.parser.calls[0][1].duration_ms == 50_000  # type: ignore[attr-defined]


def test_fractions_never_leak_into_answers() -> None:
    script = {"s": one(op="speed", target=at("0:20-0:30"), factor=0.5, factor_mode="absolute")}
    answer, _ = run("s", script=script)
    assert [(o.num, o.den) for o in answer.ops if isinstance(o, OpSpeed)] == [(1, 2)]
    assert Fraction(1, 2) == Fraction(answer.ops[0].num, answer.ops[0].den)  # type: ignore[union-attr]


# ---------------- bleep, reorder, music typed as instructions (Task 7.0) ----------------
def test_an_instruction_bleeps_a_specific_word() -> None:
    """[M2] the bleep is anchored to the word, so the Timeline effect sits on its frames."""
    text = "bleep the word rivals"
    script = {text: one(op="bleep", target=WordsTarget(quote="rivals"))}
    answer, state = run(text, script=script)
    assert answer.status == "applied"
    assert answer.summary == "Bleeped 0:36-0:37 (current time)."
    [effect] = timeline_of(state.history).audio_effects
    assert (effect.kind, effect.anchor.first_word, effect.anchor.last_word) == (
        "bleep",
        "w_0025",
        "w_0025",
    )
    assert [(s.out_in_frame, s.out_out_frame) for s in effect.out_spans] == [(1080, 1110)]


def test_an_instruction_reorders_two_segments() -> None:
    """[M2] 'cost is lower than rivals' (30-37 s) plays first; a caption on it moves too."""
    history = add_group(History(), "Add a caption 'Low' on lower", [caption(1, 23, 23, "Low")])
    text = "Move 'cost is lower than rivals' to the start"
    script = {
        text: one(
            op="reorder",
            target=WordsTarget(quote="cost is lower than rivals"),
            after=at("the start"),
        )
    }
    answer, state = run(text, make_state(history), script)
    assert answer.status == "applied"
    assert answer.summary == "Moved 'cost is lower than rivals' to the start."
    timeline = timeline_of(state.history)
    assert [(s.src_in_ms, s.src_out_ms) for s in timeline.segments] == [
        (30_000, 37_000),
        (0, 30_000),
        (37_000, 60_000),
    ]
    assert timeline.duration.ms == 60_000
    [cap] = timeline.captions
    assert cap.out_in_frame == 90  # 'lower' starts 3 s into the moved block


def test_add_background_music_is_typeable() -> None:
    text = "add some background music"
    answer, state = run(text, script={text: one(op="music", music_source="generated")})
    assert answer.status == "applied"
    assert answer.summary == "Added generated background music (seed 1)."
    [track] = timeline_of(state.history).music
    assert track.placement.model_dump() == {"whole_video": True}
    assert track.asset.ai_generated


def music_op(seed: int = 1) -> OpMusic:
    return OpMusic(
        asset_sha256="ef" * 32,
        generated_seed=seed,
        placement="whole_video",
        gain_db=-18.0,
        duck_db=-12.0,
        why=Provenance(instruction="add music"),
    )


KEEP = "undo the second edit but keep the music"


def keep_script(op: str = "restore") -> dict[str, ParseResult | LanguageError]:
    target = EditRef(hint="the second edit", ordinal=2) if op == "restore" else None
    return {KEEP: one(op=op, target=target, keep=MusicRef(hint="the music"))}


def test_restore_keeps_the_music() -> None:
    """[M6] music (g1), cut (g2), cut (g3): putting back g2 leaves the music on."""
    history = add_group(History(), "add music", [music_op()])
    history = add_group(history, "Remove 0:00-0:05", [cut(0, 5_000)])
    history = add_group(history, "Remove 0:20-0:25", [cut(20_000, 25_000)])
    before = make_state(history)
    answer, state = run(KEEP, before, keep_script())
    assert (answer.status, answer.action) == ("applied", "restore")
    assert answer.summary == "Restored: Remove 0:00-0:05. The music stays."
    assert [g.enabled for g in state.history.groups] == [True, False, True]
    assert len(timeline_of(state.history).music) == 1
    _, undone = run("undo", state)
    assert timeline_hash(timeline_of(undone.history)) == timeline_hash(timeline_of(history))


def test_restore_that_would_drop_kept_music_is_rejected() -> None:
    history = add_group(History(), "add music and cut the intro", [music_op(), cut(0, 5_000)])
    history = add_group(history, "Remove 0:20-0:25", [cut(20_000, 25_000)])
    script = {
        KEEP: one(
            op="restore",
            target=EditRef(hint="the first edit", ordinal=1),
            keep=MusicRef(hint="the music"),
        )
    }
    answer, state = run(KEEP, make_state(history), script)
    assert (answer.status, answer.code) == ("rejected", "CONFLICTS_WITH_EDIT")
    assert "music" in answer.summary
    assert state.history == history


def test_undo_with_keep_music_when_the_last_edit_added_it_is_rejected() -> None:
    history = add_group(History(), "Remove 0:00-0:05", [cut(0, 5_000)])
    history = add_group(history, "add music", [music_op()])
    answer, state = run(KEEP, make_state(history), keep_script("undo"))
    assert (answer.status, answer.code) == ("rejected", "CONFLICTS_WITH_EDIT")
    assert state.history == history


def test_keep_the_music_with_no_music_is_nothing_to_target() -> None:
    history = add_group(History(), "Remove 0:00-0:05", [cut(0, 5_000)])
    history = add_group(history, "Remove 0:20-0:25", [cut(20_000, 25_000)])
    answer, state = run(KEEP, make_state(history), keep_script())
    assert (answer.status, answer.code) == ("rejected", "NOTHING_TO_TARGET")
    assert state.history == history


def test_remove_the_music_switches_its_group_off() -> None:
    history = add_group(History(), "add a soundtrack", [music_op()])
    history = add_group(history, "Remove 0:20-0:25", [cut(20_000, 25_000)])
    text = "remove the music"
    script = {text: one(op="restore", target=MusicRef(hint="the music"))}
    answer, state = run(text, make_state(history), script)
    assert (answer.status, answer.action) == ("applied", "restore")
    assert answer.summary == "Restored: add a soundtrack."
    assert timeline_of(state.history).music == []
    assert [g.enabled for g in state.history.groups] == [False, True]


# ---------------- 7.4: references and vague asks, end to end (A2a, A2b, A3a) ----------------
def test_make_that_caption_red_with_two_captions_and_the_second_one() -> None:
    state = make_state(history_of([caption(1, 1, 5, "Welcome!")], [caption(2, 16, 20, "Pricing")]))
    script = {
        "Make that caption red": one(
            op="style_caption", target=CaptionRef(hint="that caption"), style=Style(color="red")
        )
    }
    answer, state = run("Make that caption red", state, script)
    assert answer.status == "needs_clarification"
    answer, state = run("the second one", state, script)
    assert answer.status == "applied"
    assert answer.summary == "Changed the style of caption 'Pricing'."


def test_cut_that_caption_then_restore_brings_the_caption_back() -> None:
    state = make_state(history_of([caption(1, 16, 20, "Pricing")]))
    script = {
        "Cut that caption": one(op="cut", target=CaptionRef(hint="that caption")),
        "Put the cut back": one(op="restore", target=EditRef(hint="the cut", group_type="cut")),
    }
    answer, state = run("Cut that caption", state, script)
    assert answer.status == "applied" and cuts_of(answer) == [(22_500, 29_500)]
    assert "Caption 'Pricing' removed: its words were cut." in answer.summary
    answer, state = run("Put the cut back", state, script)  # the caption group is not a cut
    assert (answer.status, answer.action) == ("applied", "restore")
    assert timeline_of(state.history).captions[0].status == "shown"


def test_put_back_what_i_removed_asks_which_cut_then_restores_it() -> None:
    history = add_group(History(), "Remove 0:10-0:20", [cut(10_000, 20_000)])
    history = add_group(history, "Add a caption 'Hi' at 0:40", [caption(1, 27, 30, "Hi")])
    history = add_group(history, "Cut the part about cost", [cut(30_000, 37_000)])
    removed = EditRef(hint="what I removed", group_type="cut")
    script = {"Put back what I removed": one(op="restore", target=removed)}
    answer, state = run("Put back what I removed", make_state(history), script)
    assert answer.status == "needs_clarification" and answer.question is not None
    assert [o.label for o in answer.question.options] == [
        "Remove 0:10-0:20",
        "Cut the part about cost",
    ]
    answer, state = run("the first one", state, script)
    assert answer.summary == "Restored: Remove 0:10-0:20."
    assert [g.enabled for g in state.history.groups] == [False, True, True]


def test_remove_0_30_0_40_twice_asks_to_cut_the_next_10_s() -> None:
    _, state = run("Remove 0:30-0:40")
    answer, state = run("Remove 0:30-0:40", state)
    assert answer.question is not None
    assert answer.question.question == (
        "You just cut 'Remove 0:30-0:40' (current time). Sending it again would cut the next "
        "10 s too (original 0:40-0:50). Cut it too?"
    )


def test_remove_everything_after_i_say_thanks_cuts_to_the_end() -> None:
    text = "Remove everything after I say thanks"
    script = {text: one(op="cut", target=WordsTarget(quote="thanks", extent="after"))}
    answer, _ = run(text, script=script)  # 'thanks' is said once in this transcript
    assert answer.status == "applied"
    assert cuts_of(answer) == [(53_500, 60_000)]
    assert answer.summary == "Cut 0:53-1:00 (current time). New length 0:53."


# ---------------- 7.5: speed overlap and targeted restore (A3d, M6) ----------------
UNDO_CUT = "Undo the second-to-last cut but keep the music"


def undo_cut_script() -> dict[str, ParseResult | LanguageError]:
    target = EditRef(hint="the second-to-last cut", ordinal=-2, group_type="cut")
    return {UNDO_CUT: one(op="undo", target=target, keep=MusicRef(hint="the music"))}


def test_undo_the_second_to_last_cut_but_keep_the_music() -> None:
    """[A3d M6] cut A, music, cut B: A goes back, B and the music stay, ONE history action."""
    history = add_group(History(), "Remove 0:00-0:05", [cut(0, 5_000)])
    history = add_group(history, "add music", [music_op()])
    history = add_group(history, "Remove 0:20-0:25", [cut(20_000, 25_000)])
    answer, state = run(UNDO_CUT, make_state(history), undo_cut_script())
    assert (answer.status, answer.action) == ("applied", "restore")
    assert answer.summary == "Undid: Remove 0:00-0:05. The music stays."
    assert [g.enabled for g in state.history.groups] == [False, True, True]
    assert len(state.history.done) == len(history.done) + 1
    assert len(timeline_of(state.history).music) == 1
    _, undone = run("undo", state)  # a bare undo takes the targeted undo back
    assert timeline_hash(timeline_of(undone.history)) == timeline_hash(timeline_of(history))


def test_undo_a_cut_that_also_added_the_kept_music_is_rejected() -> None:
    history = add_group(History(), "add music and cut the intro", [music_op(), cut(0, 5_000)])
    history = add_group(history, "Remove 0:20-0:25", [cut(20_000, 25_000)])
    answer, state = run(UNDO_CUT, make_state(history), undo_cut_script())
    assert (answer.status, answer.code) == ("rejected", "CONFLICTS_WITH_EDIT")
    assert state.history == history


def test_a_bare_undo_still_takes_back_the_last_action() -> None:
    history = add_group(History(), "Remove 0:00-0:05", [cut(0, 5_000)])
    history = add_group(history, "Remove 0:20-0:25", [cut(20_000, 25_000)])
    answer, state = run("undo", make_state(history))
    assert (answer.action, answer.summary) == ("undo", "Undid: Remove 0:20-0:25.")
    assert [g.enabled for g in state.history.groups] == [True, False]


def test_3x_faster_on_a_2x_part_is_out_of_limits() -> None:
    text = "Make 0:10-0:15 3x faster"
    script = {
        text: one(op="speed", target=at("from 0:10 to 0:15"), factor=3, factor_mode="relative")
    }
    state = make_state(history_of([speed(10_000, 20_000, 2)]))
    answer, after = run(text, state, script)
    assert (answer.status, answer.code) == ("rejected", "SPEED_OUT_OF_LIMITS")
    assert after.history == state.history


def test_make_it_faster_asks_how_much_then_speeds_up_the_sped_up_parts() -> None:
    script = {"Make it faster": one(op="speed", factor_mode="relative")}
    state = make_state(history_of([speed(10_000, 20_000, 2)]))
    answer, state = run("Make it faster", state, script)
    assert answer.status == "needs_clarification" and answer.question is not None
    assert [o.label for o in answer.question.options] == [
        "1.25x faster",
        "1.5x faster",
        "2x faster",
    ]
    answer, state = run("1.5x faster", state, script)
    assert answer.status == "applied"
    assert [(o.src_ms, o.num, o.den) for o in answer.ops if isinstance(o, OpSpeed)] == [
        ((10_000, 20_000), 3, 1)
    ]
    assert answer.summary.startswith("Sped up 0:10-0:15 to 3x (current time).")
