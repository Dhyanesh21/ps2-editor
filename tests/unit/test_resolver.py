"""Resolver (M4): Intent + Timeline + Transcript -> Operations, or a Clarification, or an error.

Fixture: tests/fixtures/fake_transcript.py (60 s, 30 fps, 'pricing' x3, 'cost' x1).
Times in the expectations are ORIGINAL ms unless a test says otherwise.
"""

import itertools
from fractions import Fraction
from typing import Literal

import pytest

from app.engine import resolver
from app.engine.history import History, add_group, toggle_off
from app.engine.models import (
    CaptionRef,
    Clarification,
    EditRef,
    Intent,
    MusicRef,
    OpCaption,
    OpCut,
    Operation,
    OpMusic,
    OpMute,
    OpReorder,
    OpSpeed,
    OpStyle,
    Provenance,
    Style,
    TimeTarget,
    TopicTarget,
    VagueTarget,
    WholeVideo,
    WordsTarget,
)
from app.engine.resolver import (
    format_time,
    resolve_edit_ref,
    resolve_intent,
    resolve_music_ref,
)
from app.engine.validator import LanguageError
from app.parser.timeexpr import parse
from tests.fixtures.fake_transcript import (
    VIEW,
    caption,
    cut,
    history_of,
    speed,
    timeline_of,
    wid,
)


def run(
    intent: Intent,
    instruction: str = "do it",
    *,
    history: History | None = None,
    fps: Fraction = Fraction(30),
    choice: str | None = None,
    scores: dict[str, float] | None = None,
    scored_by: Literal["decider", "embed"] = "decider",
    part_index: int = 0,
) -> list[Operation] | Clarification:
    history = history if history is not None else history_of()
    return resolve_intent(
        intent,
        instruction=instruction,
        part_index=part_index,
        timeline=timeline_of(history, fps),
        view=VIEW,
        history=history,
        parse_time=parse,
        choice=choice,
        scores=scores,
        scored_by=scored_by,
    )


def ops(result: list[Operation] | Clarification) -> list[Operation]:
    assert isinstance(result, list), f"expected operations, got {result!r}"
    return result


def cuts(result: list[Operation] | Clarification) -> list[tuple[int, int]]:
    out = []
    for op in ops(result):
        assert isinstance(op, OpCut)
        out.append(op.src_ms)
    return out


def clar(result: list[Operation] | Clarification) -> Clarification:
    assert isinstance(result, Clarification), f"expected a question, got {result!r}"
    return result


def code_of(intent: Intent, instruction: str = "do it", **kw: object) -> str:
    with pytest.raises(LanguageError) as error:
        run(intent, instruction, **kw)  # type: ignore[arg-type]
    return error.value.code


def cut_time(text: str) -> Intent:
    return Intent(op="cut", target=TimeTarget(time_text=text))


def named_history(*pairs: tuple[str, list[Operation]]) -> History:
    history = History()
    for instruction, group_ops in pairs:
        history = add_group(history, instruction, group_ops)
    return history


# ---------------- format_time ----------------
@pytest.mark.parametrize(
    ("ms", "want"),
    [(0, "0:00"), (7500, "0:07"), (61_000, "1:01"), (599_999, "9:59"), (3_661_000, "1:01:01")],
)
def test_format_time(ms: int, want: str) -> None:
    assert format_time(ms) == want


# ---------------- time targets ----------------
def test_cut_a_current_time_range() -> None:
    result = run(cut_time("from 0:10 to 0:20"), "cut from 0:10 to 0:20")
    assert cuts(result) == [(10_000, 20_000)]
    why = ops(result)[0].why
    assert why.instruction == "cut from 0:10 to 0:20"
    assert why.matched == "from 0:10 to 0:20"
    assert why.time_policy == "current_output"
    assert why.snapped_ms is None  # 10000 and 20000 ms are exact frames at 30 fps


def test_original_time_only_when_the_instruction_says_so() -> None:
    result = run(cut_time("from 0:10 to 0:20"), "cut from 0:10 to 0:20 in the original")
    assert ops(result)[0].why.time_policy == "original"


def test_original_time_ignores_earlier_edits() -> None:
    history = history_of([cut(20_000, 30_000)])
    result = run(cut_time("from 0:25 to 0:35"), "cut 0:25 to 0:35 in the original", history=history)
    assert cuts(result) == [(25_000, 35_000)]


def test_current_time_after_a_cut_skips_the_hole() -> None:
    # original 20-30 s is gone, so current 20 s is original 30 s
    history = history_of([cut(20_000, 30_000)])
    result = run(cut_time("from 0:15 to 0:25"), history=history)
    assert cuts(result) == [(15_000, 20_000), (30_000, 35_000)]


def test_a_range_over_three_segments_gives_one_cut_per_piece_sharing_boundaries() -> None:
    # original 20-30 s plays at 2x, so the video has three segments in a row
    history = history_of([speed(20_000, 30_000, 2)])
    result = cuts(run(cut_time("from 0:15 to 0:30"), history=history))
    assert result == [(15_000, 20_000), (20_000, 30_000), (30_000, 35_000)]
    assert all(a[1] == b[0] for a, b in itertools.pairwise(result))


def test_the_last_n_seconds() -> None:
    assert cuts(run(cut_time("the last 10 seconds"))) == [(50_000, 60_000)]


def test_everything_after() -> None:
    assert cuts(run(cut_time("everything after 0:50"))) == [(50_000, 60_000)]


def test_the_first_n_seconds() -> None:
    assert cuts(run(cut_time("the first 30 seconds"))) == [(0, 30_000)]


@pytest.mark.parametrize("text", ["from 1:30 to 1:40", "from 0:50 to 2:00"])
def test_a_range_outside_the_video_is_out_of_range(text: str) -> None:
    assert code_of(cut_time(text)) == "OUT_OF_RANGE"


def test_out_of_range_uses_the_current_length_not_the_original() -> None:
    history = history_of([cut(20_000, 30_000)])  # 50 s left
    assert code_of(cut_time("from 0:45 to 0:55"), history=history) == "OUT_OF_RANGE"


def test_a_phrase_with_no_time_is_nothing_to_target() -> None:
    assert code_of(cut_time("banana")) == "NOTHING_TO_TARGET"


def test_two_times_in_one_phrase_is_nothing_to_target() -> None:
    assert code_of(cut_time("0:10-0:20 and 0:30-0:40")) == "NOTHING_TO_TARGET"


def test_a_cut_needs_a_range_not_a_point() -> None:
    assert code_of(cut_time("at 0:10")) == "NOTHING_TO_TARGET"


# ---------------- target kinds ----------------
def test_no_target_and_vague_targets_are_nothing_to_target() -> None:
    assert code_of(Intent(op="cut")) == "NOTHING_TO_TARGET"
    assert code_of(Intent(op="cut", target=VagueTarget(hint="the boring part"))) == (
        "NOTHING_TO_TARGET"
    )


def test_a_target_that_makes_no_sense_for_the_op_is_unsupported() -> None:
    assert code_of(Intent(op="cut", target=EditRef(hint="it"))) == "UNSUPPORTED"


def test_ops_the_resolver_does_not_handle_are_unsupported() -> None:
    assert code_of(Intent(op="undo")) == "UNSUPPORTED"  # history ops never reach the resolver


# ---------------- words ----------------
def test_an_exact_quote_with_one_hit() -> None:
    result = run(Intent(op="cut", target=WordsTarget(quote="welcome to everyone")))
    assert cuts(result) == [(3_000, 7_000)]
    assert ops(result)[0].why.matched == "welcome to everyone"


def test_quotes_ignore_case_and_punctuation() -> None:
    result = run(Intent(op="cut", target=WordsTarget(quote="Welcome, TO everyone!")))
    assert cuts(result) == [(3_000, 7_000)]


def test_a_quote_across_a_sentence_boundary() -> None:
    result = run(Intent(op="cut", target=WordsTarget(quote="tools for teams")))
    assert cuts(result) == [(18_000, 22_000)]


def test_cost_appears_once() -> None:
    result = run(Intent(op="cut", target=WordsTarget(quote="cost")))
    assert cuts(result) == [(30_000, 31_000)]


def test_pricing_three_times_is_a_question_with_three_options() -> None:
    question = clar(run(Intent(op="cut", target=WordsTarget(quote="pricing")), part_index=2))
    assert question.part_index == 2
    assert "pricing" in question.question
    assert [o.option_id for o in question.options] == [
        "o_w_0007_w_0007",
        "o_w_0017_w_0017",
        "o_w_0033_w_0033",
    ]
    assert ["0:09", "0:24", "0:48"] == [o.label.split()[0] for o in question.options]
    assert all("pricing" in o.label for o in question.options)  # the 'cost' word is not offered


def test_a_choice_picks_that_hit() -> None:
    intent = Intent(op="cut", target=WordsTarget(quote="pricing"))
    result = run(intent, choice="o_w_0017_w_0017")
    assert cuts(result) == [(24_000, 25_000)]
    assert "o_w_0017_w_0017" in (ops(result)[0].why.decided_by or "")


def test_a_choice_that_is_not_an_option_is_nothing_to_target() -> None:
    intent = Intent(op="cut", target=WordsTarget(quote="pricing"))
    assert code_of(intent, choice="o_w_0001_w_0001") == "NOTHING_TO_TARGET"


def test_a_quote_that_is_not_spoken() -> None:
    assert code_of(Intent(op="cut", target=WordsTarget(quote="unicorn"))) == "NOTHING_TO_TARGET"


def test_a_quote_only_in_cut_content_is_words_not_in_edit() -> None:
    history = history_of([cut(0, 30_000)])
    intent = Intent(op="cut", target=WordsTarget(quote="welcome to everyone"))
    assert code_of(intent, history=history) == "WORDS_NOT_IN_EDIT"


def test_hits_in_cut_content_are_not_offered() -> None:
    history = history_of([cut(0, 30_000)])  # removes pricing #1 and #2
    result = run(Intent(op="cut", target=WordsTarget(quote="pricing")), history=history)
    assert cuts(result) == [(48_000, 49_000)]


# ---------------- topic ----------------
def test_topic_pricing_is_a_question_over_sentences() -> None:
    question = clar(run(Intent(op="cut", target=TopicTarget(query="pricing"))))
    assert [o.option_id for o in question.options] == [
        "o_w_0006_w_0010",
        "o_w_0016_w_0020",
        "o_w_0031_w_0035",
    ]


def test_topic_choice_cuts_that_sentence() -> None:
    result = run(Intent(op="cut", target=TopicTarget(query="pricing")), choice="o_w_0016_w_0020")
    assert cuts(result) == [(22_500, 29_500)]


def test_topic_with_no_word_match_and_no_scores_is_nothing_to_target() -> None:
    assert code_of(Intent(op="cut", target=TopicTarget(query="price"))) == "NOTHING_TO_TARGET"


def test_topic_falls_back_to_scores_when_no_word_matches() -> None:
    scores = {"s_0005": 0.9, "s_0001": 0.1}
    result = run(Intent(op="cut", target=TopicTarget(query="price")), scores=scores)
    assert cuts(result) == [(30_000, 37_000)]
    assert (ops(result)[0].why.decided_by or "").startswith("decider.score=")
    assert "0.9" in (ops(result)[0].why.decided_by or "")


def test_scores_below_the_threshold_find_nothing() -> None:
    intent = Intent(op="cut", target=TopicTarget(query="price"))
    assert code_of(intent, scores={"s_0005": 0.69}) == "NOTHING_TO_TARGET"


def test_two_scores_over_the_threshold_are_a_question() -> None:
    intent = Intent(op="cut", target=TopicTarget(query="price"))
    question = clar(run(intent, scores={"s_0005": 0.9, "s_0002": 0.8, "s_0001": 0.1}))
    assert [o.option_id for o in question.options] == ["o_w_0006_w_0010", "o_w_0021_w_0025"]


def test_word_and_score_matches_are_merged() -> None:
    # was test_a_word_match_wins_over_scores (3 options): A2c wants 'cost' shown next to 'pricing'
    intent = Intent(op="cut", target=TopicTarget(query="pricing"))
    assert len(clar(run(intent, scores={"s_0005": 0.99})).options) == 4


# ---------------- topic: embedding shortlist (A2c) ----------------
PRICING_IDS = {"o_w_0006_w_0010", "o_w_0016_w_0020", "o_w_0031_w_0035"}
COST_ID = "o_w_0021_w_0025"


def test_topic_shows_word_hits_and_meaning_hits_together() -> None:
    intent = Intent(op="cut", target=TopicTarget(query="pricing"))
    question = clar(run(intent, scores={"s_0005": 0.6, "s_0001": 0.01}, scored_by="embed"))
    assert {o.option_id for o in question.options} == PRICING_IDS | {COST_ID}


def test_embed_scores_under_the_floor_are_not_shown() -> None:
    intent = Intent(op="cut", target=TopicTarget(query="pricing"))
    question = clar(run(intent, scores={"s_0005": 0.05}, scored_by="embed"))
    assert {o.option_id for o in question.options} == PRICING_IDS


def test_one_meaning_hit_is_cut_and_says_it_came_from_embeddings() -> None:
    intent = Intent(op="cut", target=TopicTarget(query="price"))
    result = run(intent, scores={"s_0005": 0.6}, scored_by="embed")
    assert cuts(result) == [(30_000, 37_000)]
    assert (ops(result)[0].why.decided_by or "").startswith("embed.score=0.6")


def test_choosing_the_meaning_hit_cuts_it() -> None:
    intent = Intent(op="cut", target=TopicTarget(query="pricing"))
    result = run(intent, scores={"s_0005": 0.6}, scored_by="embed", choice=COST_ID)
    assert cuts(result) == [(30_000, 37_000)]


def test_topic_shortlist_is_capped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(resolver, "TOPIC_OPTIONS_MAX", 3)
    intent = Intent(op="cut", target=TopicTarget(query="pricing"))
    question = clar(run(intent, scores={"s_0005": 0.6}, scored_by="embed"))
    assert len(question.options) == 3


def test_topic_speaker_filter() -> None:
    assert (
        len(
            clar(
                run(Intent(op="cut", target=TopicTarget(query="pricing", speaker="speaker_1")))
            ).options
        )
        == 3
    )
    assert code_of(Intent(op="cut", target=TopicTarget(query="pricing", speaker="speaker_2"))) == (
        "NOTHING_TO_TARGET"
    )


@pytest.mark.parametrize("who", ["host", "guest"])
def test_host_and_guest_are_not_known_yet(who: str) -> None:
    intent = Intent(op="cut", target=TopicTarget(query="pricing", speaker=who))  # type: ignore[arg-type]
    assert code_of(intent) == "UNSUPPORTED"


# ---------------- whole video ----------------
def test_speed_the_whole_video() -> None:
    intent = Intent(op="speed", target=WholeVideo(), factor=2, factor_mode="absolute")
    assert ops(run(intent)) == [
        OpSpeed(src_ms=(0, 60_000), num=2, den=1, why=ops(run(intent))[0].why)
    ]


def test_mute_the_whole_video_anchors_first_to_last_word() -> None:
    result = ops(run(Intent(op="mute", target=WholeVideo())))
    assert len(result) == 1
    assert isinstance(result[0], OpMute)
    assert (result[0].op, result[0].anchor.first_word, result[0].anchor.last_word) == (
        "mute",
        wid(1),
        wid(40),
    )


def test_cut_the_whole_video_is_returned_for_the_validator_to_reject() -> None:
    assert cuts(run(Intent(op="cut", target=WholeVideo()))) == [(0, 60_000)]


def test_whole_video_after_a_cut_skips_the_hole() -> None:
    history = history_of([cut(20_000, 30_000)])
    result = run(Intent(op="cut", target=WholeVideo()), history=history)
    assert cuts(result) == [(0, 20_000), (30_000, 60_000)]


# ---------------- keep_only ----------------
def test_keep_only_cuts_the_complement() -> None:
    result = run(Intent(op="keep_only", target=TimeTarget(time_text="from 0:10 to 0:20")))
    assert cuts(result) == [(0, 10_000), (20_000, 60_000)]


def test_keep_only_the_start_is_one_cut() -> None:
    result = run(Intent(op="keep_only", target=TimeTarget(time_text="the first 30 seconds")))
    assert cuts(result) == [(30_000, 60_000)]


def test_keep_only_after_an_earlier_cut_uses_current_time() -> None:
    history = history_of([cut(20_000, 30_000)])
    result = run(
        Intent(op="keep_only", target=TimeTarget(time_text="from 0:10 to 0:30")), history=history
    )
    assert cuts(result) == [(0, 10_000), (40_000, 60_000)]


def test_keep_only_everything_is_nothing_to_target() -> None:
    intent = Intent(op="keep_only", target=TimeTarget(time_text="from 0:00 to 1:00"))
    assert code_of(intent) == "NOTHING_TO_TARGET"


# ---------------- speed ----------------
def speed_intent(
    factor: float | None, mode: str | None = "absolute", span: str = "from 0:10 to 0:20"
) -> Intent:
    return Intent(
        op="speed",
        target=TimeTarget(time_text=span),
        factor=factor,
        factor_mode=mode,  # type: ignore[arg-type]
    )


def speeds(result: list[Operation] | Clarification) -> list[tuple[tuple[int, int], int, int]]:
    out = []
    for op in ops(result):
        assert isinstance(op, OpSpeed)
        out.append((op.src_ms, op.num, op.den))
    return out


@pytest.mark.parametrize(
    ("factor", "num", "den"),
    [(2, 2, 1), (2.0, 2, 1), (0.5, 1, 2), (1.5, 3, 2), (0.75, 3, 4), (0.1, 1, 10), (3, 3, 1)],
)
def test_speed_factors_become_exact_fractions(factor: float, num: int, den: int) -> None:
    assert speeds(run(speed_intent(factor))) == [((10_000, 20_000), num, den)]


def test_no_factor_mode_means_absolute() -> None:
    assert speeds(run(speed_intent(2, None))) == [((10_000, 20_000), 2, 1)]


def test_relative_speed_multiplies_the_current_speed() -> None:
    history = history_of([speed(10_000, 20_000, 2)])  # plays at 2x, current 10-15 s
    result = run(speed_intent(2, "relative", "from 0:10 to 0:15"), history=history)
    assert speeds(result) == [((10_000, 20_000), 4, 1)]


def test_relative_speed_over_several_segments_multiplies_each() -> None:
    history = history_of([speed(20_000, 30_000, 2)])
    result = run(speed_intent(1.5, "relative", "from 0:10 to 0:30"), history=history)
    assert speeds(result) == [
        ((10_000, 20_000), 3, 2),
        ((20_000, 30_000), 3, 1),
        ((30_000, 35_000), 3, 2),
    ]


def test_absolute_speed_over_several_segments_sets_each_piece() -> None:
    history = history_of([speed(20_000, 30_000, 2)])
    result = run(speed_intent(2, "absolute", "from 0:10 to 0:30"), history=history)
    assert speeds(result) == [
        ((10_000, 20_000), 2, 1),
        ((20_000, 30_000), 2, 1),
        ((30_000, 35_000), 2, 1),
    ]


def test_speed_without_a_factor_is_unsupported() -> None:
    assert code_of(speed_intent(None)) == "UNSUPPORTED"


@pytest.mark.parametrize("factor", [0, -2])
def test_a_factor_that_is_not_positive_is_out_of_limits(factor: float) -> None:
    assert code_of(speed_intent(factor)) == "SPEED_OUT_OF_LIMITS"


def test_the_resolver_does_not_judge_the_limit() -> None:
    assert speeds(run(speed_intent(10))) == [((10_000, 20_000), 10, 1)]  # the validator rejects it


# ---------------- mute ----------------
def test_mute_anchors_the_words_inside_the_range() -> None:
    result = ops(run(Intent(op="mute", target=TimeTarget(time_text="from 0:10 to 0:12"))))
    assert len(result) == 1
    assert isinstance(result[0], OpMute)
    assert (result[0].anchor.first_word, result[0].anchor.last_word) == (wid(8), wid(8))


def test_mute_over_silence_is_nothing_to_target() -> None:
    intent = Intent(op="mute", target=TimeTarget(time_text="from 0:14.6 to 0:14.9"))
    assert code_of(intent) == "NOTHING_TO_TARGET"


# ---------------- caption ----------------
def caption_intent(span: str, text: str | None = "Hi", style: Style | None = None) -> Intent:
    return Intent(op="caption", target=TimeTarget(time_text=span), text=text, style=style)


def only_caption(result: list[Operation] | Clarification) -> OpCaption:
    (op,) = ops(result)
    assert isinstance(op, OpCaption)
    return op


def test_a_caption_at_a_moment_anchors_the_sentence_it_falls_in() -> None:
    op = only_caption(run(caption_intent("at 0:10")))
    assert (op.caption_id, op.anchor.first_word, op.anchor.last_word) == (
        "cap_0001",
        wid(6),
        wid(10),
    )
    assert (op.text, op.kind) == ("Hi", "caption")


def test_a_moment_between_sentences_uses_the_next_sentence() -> None:
    op = only_caption(run(caption_intent("at 0:07.2")))
    assert (op.anchor.first_word, op.anchor.last_word) == (wid(6), wid(10))


def test_a_caption_over_a_range_anchors_the_words_in_it() -> None:
    op = only_caption(run(caption_intent("from 0:10 to 0:20")))
    assert (op.anchor.first_word, op.anchor.last_word) == (wid(8), wid(14))


def test_caption_ids_count_up_and_are_never_reused() -> None:
    history = history_of([caption(1, 1, 5, "Welcome!")])
    assert only_caption(run(caption_intent("at 0:10"), history=history)).caption_id == "cap_0002"
    off = toggle_off(history, "g_0001")  # a switched-off caption keeps its number
    assert only_caption(run(caption_intent("at 0:10"), history=off)).caption_id == "cap_0002"


def test_caption_time_is_current_time() -> None:
    history = history_of([cut(0, 10_000)])  # current 0:05 is original 0:15
    op = only_caption(run(caption_intent("at 0:05"), history=history))
    assert (op.anchor.first_word, op.anchor.last_word) == (wid(11), wid(15))


@pytest.mark.parametrize("when", ["at 5:00", "at 1:00"])
def test_a_caption_at_or_after_the_end_is_out_of_range(when: str) -> None:
    assert code_of(caption_intent(when)) == "OUT_OF_RANGE"


@pytest.mark.parametrize("bare", ["10 seconds", "ten seconds"])
def test_a_caption_at_a_bare_duration_is_that_moment(bare: str) -> None:
    """[H3] the model often drops "at" from "at 80 seconds": a caption still lands there."""
    at = only_caption(run(caption_intent("at 0:10")))
    op = only_caption(run(caption_intent(bare)))
    assert (op.anchor.first_word, op.anchor.last_word) == (
        at.anchor.first_word,
        at.anchor.last_word,
    )


def test_a_bare_duration_past_the_end_is_out_of_range_not_unreadable() -> None:
    assert code_of(caption_intent("a minute twenty")) == "OUT_OF_RANGE"  # 1:20 on a 1:00 video


def test_a_bare_duration_is_still_no_range_for_a_cut() -> None:
    """'cut 80 seconds' says how long, not where: it stays unreadable as a place (timeexpr)."""
    assert code_of(cut_time("10 seconds")) == "NOTHING_TO_TARGET"


@pytest.mark.parametrize("when", ["at 5:00", "5:00", "a minute twenty"])
def test_a_caption_with_no_text_past_the_end_is_out_of_range(when: str) -> None:
    """[H3] "add a caption at 5:00" on a shorter video: the time is the problem to report."""
    assert code_of(caption_intent(when, text=None)) == "OUT_OF_RANGE"


def test_a_caption_with_no_text_inside_the_video_still_asks_for_the_text() -> None:
    assert code_of(caption_intent("at 0:10", text=None)) == "UNSUPPORTED"


def test_a_caption_needs_text() -> None:
    assert code_of(caption_intent("at 0:10", text=None)) == "UNSUPPORTED"


def test_caption_style_passes_through_and_relative_size_becomes_concrete() -> None:
    op = only_caption(run(caption_intent("at 0:10", style=Style(color="yellow", position="top"))))
    assert (op.style.color, op.style.position, op.style.size) == ("yellow", "top", None)
    assert (
        only_caption(run(caption_intent("at 0:10", style=Style(size="bigger")))).style.size == "l"
    )


# ---------------- caption_ref / style_caption ----------------
def style_intent(style: Style | None) -> Intent:
    return Intent(op="style_caption", target=CaptionRef(hint="it"), style=style)


def only_style(result: list[Operation] | Clarification) -> OpStyle:
    (op,) = ops(result)
    assert isinstance(op, OpStyle)
    return op


def test_make_it_bigger_with_no_caption() -> None:
    assert code_of(style_intent(Style(size="bigger")), "make it bigger") == "NOTHING_TO_TARGET"


@pytest.mark.parametrize(
    ("start", "change", "want"),
    [
        ("s", "bigger", "m"),
        ("m", "bigger", "l"),
        ("xl", "bigger", "xl"),
        ("m", "smaller", "s"),
        ("s", "smaller", "s"),
        (None, "bigger", "l"),  # no size set means the default, m
    ],
)
def test_bigger_and_smaller_step_the_size(start: str | None, change: str, want: str) -> None:
    history = history_of([caption(1, 1, 5, "Welcome!", Style(size=start))])  # type: ignore[arg-type]
    result = run(style_intent(Style(size=change)), history=history)  # type: ignore[arg-type]
    op = only_style(result)
    assert (op.caption_id, op.style.size, op.style.color) == ("cap_0001", want, None)


def test_an_absolute_style_passes_through() -> None:
    history = history_of([caption(1, 1, 5, "Welcome!")])
    op = only_style(run(style_intent(Style(color="red")), history=history))
    assert (op.style.color, op.style.size) == ("red", None)


def test_two_captions_are_a_question_and_a_choice_picks_one() -> None:
    history = history_of([caption(1, 1, 5, "Welcome!")], [caption(2, 16, 20, "Pricing")])
    question = clar(run(style_intent(Style(color="red")), history=history))
    assert [o.option_id for o in question.options] == ["o_cap_0001", "o_cap_0002"]
    assert "Welcome!" in question.options[0].label
    chosen = run(style_intent(Style(color="red")), history=history, choice="o_cap_0002")
    assert only_style(chosen).caption_id == "cap_0002"


def test_styling_without_a_style_is_unsupported() -> None:
    history = history_of([caption(1, 1, 5, "Welcome!")])
    assert code_of(style_intent(None), history=history) == "UNSUPPORTED"


def test_styling_a_time_instead_of_a_caption_says_how_to_point_at_one() -> None:
    """A2a: the target must be a caption reference; the message gives an example that works,
    and asks for no exact phrase."""
    history = history_of([caption(1, 1, 5, "Welcome!")])
    intent = Intent(
        op="style_caption", target=TimeTarget(time_text="0:42"), style=Style(size="bigger")
    )
    with pytest.raises(LanguageError) as raised:
        run(intent, history=history)
    assert raised.value.code == "UNSUPPORTED"
    assert "make the caption bigger" in raised.value.message
    assert "can only" not in raised.value.message


# ---------------- edit_ref ----------------
def three_edits() -> History:
    return named_history(
        ("cut the intro", [cut(0, 5_000)]),
        ("speed up 1:00 to 1:30", [speed(30_000, 40_000, 2)]),
        ("cut 0:40-0:50", [cut(40_000, 50_000)]),
    )


GroupType = Literal[
    "cut", "speed", "reorder", "mute", "bleep", "caption", "style_caption", "protect_pause", "music"
]


def edit(
    hint: str,
    history: History,
    choice: str | None = None,
    *,
    ordinal: int | None = None,
    group_type: GroupType | None = None,
) -> str | Clarification:
    return resolve_edit_ref(
        EditRef(hint=hint, ordinal=ordinal, group_type=group_type),
        instruction="restore " + hint,
        part_index=0,
        history=history,
        choice=choice,
    )


@pytest.mark.parametrize(
    ("hint", "ordinal", "want"),
    [
        ("the last edit", -1, "g_0003"),
        ("the previous edit", -1, "g_0003"),
        ("the first one", 1, "g_0001"),
        ("the intro", None, "g_0001"),
        ("the speed change", None, "g_0002"),
    ],
)
def test_edit_ref_by_position_or_words(hint: str, ordinal: int | None, want: str) -> None:
    assert edit(hint, three_edits(), ordinal=ordinal) == want


def test_edit_ref_with_several_matches_is_a_question() -> None:
    question = edit("the cut", three_edits(), group_type="cut")
    assert isinstance(question, Clarification)
    assert [o.option_id for o in question.options] == ["o_g_0001", "o_g_0003"]
    assert edit("the cut", three_edits(), choice="o_g_0003", group_type="cut") == "g_0003"


def test_edit_ref_with_no_match_or_no_history() -> None:
    with pytest.raises(LanguageError) as none:
        edit("the pricing", three_edits())
    with pytest.raises(LanguageError) as empty:
        edit("the last edit", History(), ordinal=-1)
    assert (none.value.code, empty.value.code) == ("NOTHING_TO_TARGET", "NOTHING_TO_TARGET")


def test_edit_ref_skips_switched_off_groups() -> None:
    history = toggle_off(three_edits(), "g_0003")
    assert edit("the last edit", history, ordinal=-1) == "g_0002"


def test_edit_ref_it_with_one_edit() -> None:
    history = named_history(("cut the intro", [cut(0, 5_000)]))
    assert edit("that", history) == "g_0001"


# ---- "the intro" when no edit says so: the cut that took the beginning (brief step 5) ----
def brief_edits() -> History:
    """The brief's history before step 5: no instruction mentions 'intro'."""
    return named_history(
        ("Add a caption 'Welcome!' when I say welcome to the channel", [caption(1, 1, 5, "Hi")]),
        ("Cut the first 30 seconds", [cut(0, 30_000)]),
        ("Remove the part about pricing", [cut(40_000, 42_000)]),
        ("Speed up from 1:00 to 1:30 by 2x", [speed(45_000, 55_000, 2)]),
    )


@pytest.mark.parametrize("hint", ["the intro", "the beginning", "the start", "the opening"])
def test_the_intro_is_the_cut_that_starts_at_the_beginning(hint: str) -> None:
    assert edit(hint, brief_edits()) == "g_0002"


def test_the_intro_with_no_cut_at_the_beginning_is_nothing_to_target() -> None:
    history = named_history(
        ("Remove the part about pricing", [cut(40_000, 42_000)]),
        ("Speed up the start by 2x", [speed(0, 10_000, 2)]),  # a speed-up removes nothing
    )
    with pytest.raises(LanguageError) as error:
        edit("the intro", history)
    assert error.value.code == "NOTHING_TO_TARGET"


def test_an_intro_cut_already_put_back_is_not_meant_again() -> None:
    with pytest.raises(LanguageError) as error:
        edit("the intro", toggle_off(brief_edits(), "g_0002"))
    assert error.value.code == "NOTHING_TO_TARGET"


def test_an_edit_that_names_the_intro_wins_over_the_cut_at_the_beginning() -> None:
    history = named_history(
        ("Cut the first 30 seconds", [cut(0, 30_000)]),
        ("Cut the intro music", [cut(40_000, 45_000)]),
    )
    assert edit("the intro", history) == "g_0002"


def test_two_cuts_at_the_beginning_ask_which() -> None:
    history = named_history(
        ("Cut the first 5 seconds", [cut(0, 5_000)]),
        ("Remove 0:00-0:20 of the original", [cut(0, 20_000)]),
    )
    question = edit("the intro", history)
    assert isinstance(question, Clarification)
    assert [o.option_id for o in question.options] == ["o_g_0001", "o_g_0002"]


# ---------------- bleep [M2] ----------------
def test_bleep_targets_the_quoted_word() -> None:
    result = ops(run(Intent(op="bleep", target=WordsTarget(quote="rivals")), "bleep rivals"))
    assert len(result) == 1
    op = result[0]
    assert isinstance(op, OpMute) and op.op == "bleep"
    assert (op.anchor.first_word, op.anchor.last_word) == (wid(25), wid(25))
    assert op.why.matched == "rivals"
    assert op.why.time_policy == "current_output"


def test_bleep_a_time_range_anchors_the_words_inside() -> None:
    [op] = ops(run(Intent(op="bleep", target=TimeTarget(time_text="from 0:10 to 0:12"))))
    assert isinstance(op, OpMute)
    assert (op.op, op.anchor.first_word, op.anchor.last_word) == ("bleep", wid(8), wid(8))


# ---------------- reorder [M2] ----------------
def reorder(target: str, after: str | None = None, *, words: bool = False) -> Intent:
    where: WordsTarget | TimeTarget | None = None
    if after is not None:
        where = WordsTarget(quote=after) if words else TimeTarget(time_text=after)
    return Intent(op="reorder", target=WordsTarget(quote=target), after=where)


def only_reorder(result: list[Operation] | Clarification) -> OpReorder:
    [op] = ops(result)
    assert isinstance(op, OpReorder)
    return op


@pytest.mark.parametrize("start", [None, "the start", "the beginning"])
def test_reorder_moves_a_quoted_sentence_to_the_start(start: str | None) -> None:
    op = only_reorder(run(reorder("cost is lower than rivals", start)))
    assert (op.block.first_word, op.block.last_word) == (wid(21), wid(25))
    assert op.after_word is None
    assert op.why.matched is not None and "cost is lower than rivals" in op.why.matched


def test_reorder_after_a_quoted_word() -> None:
    intent = reorder("thanks for watching see you", "welcome to everyone", words=True)
    op = only_reorder(run(intent))
    assert (op.block.first_word, op.block.last_word, op.after_word) == (wid(36), wid(40), wid(5))


def test_reorder_to_the_end_goes_after_the_last_playing_word_outside_the_block() -> None:
    history = history_of([cut(52_500, 60_000)])  # the last sentence is gone
    op = only_reorder(run(reorder("hello and welcome", "the end"), history=history))
    assert op.after_word == wid(35)


def test_reorder_after_a_time_point_goes_after_the_last_word_before_it() -> None:
    op = only_reorder(run(reorder("thanks for watching", "at 0:15")))
    assert op.after_word == wid(10)  # 'simple' ends at 14.5 s; 'we' starts at 15.0 s


def test_reorder_after_a_word_inside_the_block_is_reorder_into_self() -> None:
    intent = reorder("our pricing is very simple", "is very", words=True)
    assert code_of(intent) == "REORDER_INTO_SELF"


def test_reorder_of_silence_is_nothing_to_target() -> None:
    intent = Intent(op="reorder", target=TimeTarget(time_text="from 0:14.6 to 0:14.9"))
    assert code_of(intent) == "NOTHING_TO_TARGET"


def test_an_ambiguous_place_to_move_to_is_nothing_to_target() -> None:
    assert code_of(reorder("cost is lower", "pricing", words=True)) == "NOTHING_TO_TARGET"


# ---------------- music [M6] ----------------
def music_op(seed: int) -> OpMusic:
    return OpMusic(
        asset_sha256="ef" * 32,
        generated_seed=seed,
        placement="whole_video",
        gain_db=-18.0,
        duck_db=-12.0,
        why=Provenance(instruction="add music"),
    )


def only_music(result: list[Operation] | Clarification) -> OpMusic:
    [op] = ops(result)
    assert isinstance(op, OpMusic)
    return op


def test_music_goes_under_the_whole_video_with_a_seed_and_a_stable_asset_hash() -> None:
    first = only_music(run(Intent(op="music"), "add background music"))
    again = only_music(run(Intent(op="music", target=WholeVideo()), "add background music"))
    assert first.placement == "whole_video"
    assert (first.generated_seed, first.asset_sha256) == (again.generated_seed, again.asset_sha256)
    assert first.generated_seed == 1
    assert first.gain_db < 0 and first.duck_db < 0


def test_music_seed_counts_every_music_op_ever_added() -> None:
    history = toggle_off(history_of([music_op(1)]), "g_0001")  # switched off still counts
    op = only_music(run(Intent(op="music"), history=history))
    assert op.generated_seed == 2
    assert op.asset_sha256 != only_music(run(Intent(op="music"))).asset_sha256


def test_music_on_words_is_unsupported() -> None:
    assert code_of(Intent(op="music", target=WordsTarget(quote="pricing"))) == "UNSUPPORTED"


def test_uploaded_music_is_unsupported() -> None:
    assert code_of(Intent(op="music", music_source="uploaded")) == "UNSUPPORTED"


def music(history: History, choice: str | None = None) -> str | Clarification:
    return resolve_music_ref(
        MusicRef(hint="the music"),
        instruction="remove the music",
        part_index=0,
        history=history,
        choice=choice,
    )


def test_music_ref_finds_the_music_group_by_its_op_not_its_words() -> None:
    history = named_history(
        ("cut the intro", [cut(0, 5_000)]),
        ("add a soundtrack", [music_op(1)]),  # the word 'music' is never said
        ("cut 0:40-0:50", [cut(40_000, 50_000)]),
    )
    assert music(history) == "g_0002"


def test_music_ref_with_no_music_is_nothing_to_target() -> None:
    history = toggle_off(named_history(("add music", [music_op(1)])), "g_0001")
    with pytest.raises(LanguageError) as error:
        music(history)
    assert error.value.code == "NOTHING_TO_TARGET"


def test_two_music_groups_ask_which() -> None:
    history = named_history(("add music", [music_op(1)]), ("add other music", [music_op(2)]))
    question = music(history)
    assert isinstance(question, Clarification)
    assert [o.option_id for o in question.options] == ["o_g_0001", "o_g_0002"]
    assert music(history, choice="o_g_0002") == "g_0002"


# ---------------- 7.4: "that caption" as a place (A2a) ----------------
def cut_caption() -> Intent:
    return Intent(op="cut", target=CaptionRef(hint="that caption"))


def test_cut_that_caption_cuts_the_words_it_sits_on() -> None:
    history = history_of([caption(1, 16, 20, "Pricing")])
    result = run(cut_caption(), "cut that caption", history=history)
    assert cuts(result) == [(22_500, 29_500)]
    assert ops(result)[0].why.matched == "caption cap_0001 'Pricing'"


def test_that_caption_with_two_captions_asks_and_the_second_one_picks_the_second() -> None:
    history = history_of([caption(1, 1, 5, "Welcome!")], [caption(2, 16, 20, "Pricing")])
    question = clar(run(cut_caption(), history=history))
    assert question.question == "Which caption do you mean?"
    assert [o.option_id for o in question.options] == ["o_cap_0001", "o_cap_0002"]
    assert cuts(run(cut_caption(), history=history, choice="o_cap_0002")) == [(22_500, 29_500)]


def test_a_hidden_caption_is_not_offered() -> None:
    # caption 1 sits on words 1-5; cutting 0-7 s hides it, so 'that caption' can only be cap_0002
    history = history_of(
        [caption(1, 1, 5, "Welcome!")], [caption(2, 16, 20, "Pricing")], [cut(0, 7_000)]
    )
    assert cuts(run(cut_caption(), history=history)) == [(22_500, 29_500)]


def test_that_caption_with_no_caption_is_nothing_to_target() -> None:
    assert code_of(cut_caption()) == "NOTHING_TO_TARGET"


def test_bleep_that_caption_anchors_its_words() -> None:
    history = history_of([caption(1, 16, 20, "Pricing")])
    (op,) = ops(run(Intent(op="bleep", target=CaptionRef(hint="it")), history=history))
    assert isinstance(op, OpMute)
    assert (op.anchor.first_word, op.anchor.last_word) == (wid(16), wid(20))


# ---------------- 7.4: "remove everything after I say thanks" (A2a) ----------------
# The fake transcript with every 'pricing' said as 'thanks': with w36 that is 'thanks' x4, like
# Clip A (34 s, 116 s, 178 s, 202 s).
THANKS_VIEW = VIEW.model_copy(
    update={
        "words": tuple(
            w.model_copy(update={"text": "thanks"}) if w.text == "pricing" else w
            for w in VIEW.words
        )
    }
)
AFTER_THANKS = Intent(op="cut", target=WordsTarget(quote="thanks", extent="after"))
BEFORE_THANKS = Intent(op="cut", target=WordsTarget(quote="thanks", extent="before"))


def run_thanks(
    intent: Intent, *, history: History | None = None, choice: str | None = None
) -> list[Operation] | Clarification:
    history = history if history is not None else History()
    return resolve_intent(
        intent,
        instruction="Remove everything after I say thanks",
        part_index=0,
        timeline=timeline_of(history),
        view=THANKS_VIEW,
        history=history,
        parse_time=parse,
        choice=choice,
    )


def test_everything_after_thanks_said_four_times_asks_which() -> None:
    question = clar(run_thanks(AFTER_THANKS))
    assert question.question == "'thanks' is said 4 times. Which one do you mean?"
    assert [o.option_id for o in question.options] == [
        "o_w_0007_w_0007",
        "o_w_0017_w_0017",
        "o_w_0033_w_0033",
        "o_w_0036_w_0036",
    ]
    assert [o.label.split()[0] for o in question.options] == ["0:09", "0:24", "0:48", "0:52"]


def test_the_third_thanks_cuts_from_the_end_of_that_word_to_the_end() -> None:
    result = run_thanks(AFTER_THANKS, choice="o_w_0033_w_0033")
    assert cuts(result) == [(49_000, 60_000)]  # 'thanks' (w33) ends at 49 s
    assert ops(result)[0].why.matched == "everything after 'thanks' at 0:48"


def test_everything_after_is_current_time_after_an_earlier_cut() -> None:
    # 10-20 s were cut first; the hits left keep their ORIGINAL ms, and only what still
    # plays after the word is cut (the earlier hole is not cut again)
    history = history_of([cut(10_000, 20_000)])
    question = clar(run_thanks(AFTER_THANKS, history=history))
    assert [o.label.split()[0] for o in question.options] == ["0:09", "0:14", "0:38", "0:42"]
    # 'thanks' (w7) ends at 10 s, right where the hole starts: what plays next is 20 s on
    result = run_thanks(AFTER_THANKS, history=history, choice="o_w_0007_w_0007")
    assert cuts(result) == [(20_000, 60_000)]


def test_everything_before_thanks_cuts_from_the_start_to_that_word() -> None:
    result = run_thanks(BEFORE_THANKS, choice="o_w_0017_w_0017")
    assert cuts(result) == [(0, 24_000)]  # 'thanks' (w17) starts at 24 s
    assert ops(result)[0].why.matched == "everything before 'thanks' at 0:24"


def test_after_the_last_words_cuts_only_the_silence_left() -> None:
    result = run(Intent(op="cut", target=WordsTarget(quote="see you", extent="after")))
    assert cuts(result) == [(59_500, 60_000)]


# ---------------- 7.4: "put back what I removed" (A2b) ----------------
# The parser marks a removal with group_type "cut" (7.5): the hint's words are never read.
def two_cuts_and_a_caption() -> History:
    return named_history(
        ("Remove 0:10-0:20", [cut(10_000, 20_000)]),
        ("Add a caption 'Hi' at 0:40", [caption(1, 27, 30, "Hi")]),
        ("Cut the part about cost", [cut(30_000, 37_000)]),
    )


@pytest.mark.parametrize("hint", ["what I removed", "the part I cut", "what I deleted"])
def test_put_back_what_i_removed_asks_among_the_cuts_only(hint: str) -> None:
    question = edit(hint, two_cuts_and_a_caption(), group_type="cut")
    assert isinstance(question, Clarification)
    assert [o.option_id for o in question.options] == ["o_g_0001", "o_g_0003"]  # never guessed
    assert edit(hint, two_cuts_and_a_caption(), choice="o_g_0001", group_type="cut") == "g_0001"


def test_put_back_what_i_removed_with_one_cut_needs_no_question() -> None:
    history = named_history(
        ("Add a caption 'Hi' at 0:40", [caption(1, 27, 30, "Hi")]),
        ("Remove 0:10-0:20", [cut(10_000, 20_000)]),
    )
    assert edit("what I removed", history, group_type="cut") == "g_0002"


def test_put_back_what_i_removed_with_no_cut_is_nothing_to_target() -> None:
    history = named_history(("Add a caption 'Hi' at 0:40", [caption(1, 27, 30, "Hi")]))
    with pytest.raises(LanguageError) as error:
        edit("what I removed", history, group_type="cut")
    assert error.value.code == "NOTHING_TO_TARGET"


def test_two_edits_with_the_same_words_get_labels_that_tell_them_apart() -> None:
    history = named_history(
        ("Remove 0:30-0:40", [cut(30_000, 40_000)]),
        ("Remove 0:30-0:40", [cut(40_000, 50_000)]),
    )
    question = edit("what I removed", history, group_type="cut")
    assert isinstance(question, Clarification)
    assert [o.label for o in question.options] == [
        "Remove 0:30-0:40 (edit 1)",
        "Remove 0:30-0:40 (edit 2)",
    ]


# ---------------- 7.5: ordinal + group_type pick a past edit (A3d, M6) ----------------
def cut_music_caption_cut() -> History:
    return named_history(
        ("Remove 0:10-0:20", [cut(10_000, 20_000)]),
        ("add background music", [music_op(1)]),
        ("Add a caption 'Hi' at 0:40", [caption(1, 27, 30, "Hi")]),
        ("Remove 0:30-0:40", [cut(30_000, 40_000)]),
    )


def test_the_second_to_last_cut_counts_cut_groups_only() -> None:
    assert edit(
        "the second-to-last cut", cut_music_caption_cut(), ordinal=-2, group_type="cut"
    ) == ("g_0001")


def test_an_ordinal_without_a_group_type_counts_every_edit() -> None:
    assert edit("the second-to-last edit", cut_music_caption_cut(), ordinal=-2) == "g_0003"
    assert edit("the second edit", cut_music_caption_cut(), ordinal=2) == "g_0002"


def test_the_first_cut_and_the_last_cut() -> None:
    history = cut_music_caption_cut()
    assert edit("the first cut", history, ordinal=1, group_type="cut") == "g_0001"
    assert edit("the last cut", history, ordinal=-1, group_type="cut") == "g_0004"


def test_switched_off_cuts_are_not_counted() -> None:
    history = toggle_off(cut_music_caption_cut(), "g_0004")
    with pytest.raises(LanguageError) as error:
        edit("the second-to-last cut", history, ordinal=-2, group_type="cut")
    assert (error.value.code, error.value.message) == ("NOTHING_TO_TARGET", "There is only 1 cut")


@pytest.mark.parametrize("ordinal", [3, -3, 0])
def test_an_ordinal_past_the_cuts_is_nothing_to_target(ordinal: int) -> None:
    with pytest.raises(LanguageError) as error:
        edit("that cut", cut_music_caption_cut(), ordinal=ordinal, group_type="cut")
    assert (error.value.code, error.value.message) == ("NOTHING_TO_TARGET", "There are only 2 cuts")


def test_a_group_type_nobody_made_is_nothing_to_target() -> None:
    with pytest.raises(LanguageError) as error:
        edit("the speed change", cut_music_caption_cut(), group_type="speed")
    assert error.value.code == "NOTHING_TO_TARGET"


def test_a_cut_group_also_counts_keep_only_fillers_and_pauses() -> None:
    history = named_history(
        ("Keep only 0:00-0:50", [cut(50_000, 60_000)]),  # keep_only is stored as cuts
        ("Speed up 0:10-0:20 by 2x", [speed(10_000, 20_000, 2)]),
    )
    assert edit("the cut", history, group_type="cut") == "g_0001"


def test_position_words_in_the_hint_are_never_read() -> None:
    """The old bug: 'second' won over 'to last' and gave the 2nd of ALL groups. With no ordinal
    field the hint is only content words, and no edit says 'second' or 'last'."""
    with pytest.raises(LanguageError) as error:
        edit("the second to last cut", cut_music_caption_cut())
    assert error.value.code == "NOTHING_TO_TARGET"


# ---------------- 7.5: "make it faster" with no number asks how much (A3d) ----------------
def faster(target: TimeTarget | WholeVideo | EditRef | None = None) -> Intent:
    return Intent(op="speed", target=target, factor=None, factor_mode="relative")


def two_speeds() -> History:
    return history_of([speed(10_000, 20_000, 2)], [speed(30_000, 40_000, 3, 2)])


@pytest.mark.parametrize("target", [None, WholeVideo(), EditRef(hint="it")])
def test_faster_with_no_number_asks_how_much(
    target: TimeTarget | WholeVideo | EditRef | None,
) -> None:
    question = clar(run(faster(target), "make it faster", history=two_speeds()))
    assert [(o.option_id, o.label) for o in question.options] == [
        ("o_faster_5_4", "1.25x faster"),
        ("o_faster_3_2", "1.5x faster"),
        ("o_faster_2", "2x faster"),
    ]
    assert question.question == "How much faster? The sped-up parts play at 2x and 1.5x now."


def test_faster_multiplies_only_the_sped_up_parts() -> None:
    result = run(faster(), "make it faster", history=two_speeds(), choice="o_faster_3_2")
    assert speeds(result) == [((10_000, 20_000), 3, 1), ((30_000, 40_000), 9, 4)]  # 1x parts: no op


def test_faster_leaves_out_a_choice_that_passes_4x() -> None:
    history = history_of([speed(10_000, 20_000, 3)])
    question = clar(run(faster(), "make it faster", history=history))
    assert [o.option_id for o in question.options] == ["o_faster_5_4"]  # 3x * 1.5 = 4.5x


def test_faster_at_4x_already_is_out_of_limits() -> None:
    history = history_of([speed(10_000, 20_000, 4)])
    assert code_of(faster(), "make it faster", history=history) == "SPEED_OUT_OF_LIMITS"


def test_faster_with_nothing_sped_up_means_the_whole_video() -> None:
    question = clar(run(faster(), "make it faster"))
    assert question.question == "How much faster? It all plays at 1x now."
    assert speeds(run(faster(), "make it faster", choice="o_faster_2")) == [((0, 60_000), 2, 1)]


def test_faster_on_a_named_time_uses_that_time() -> None:
    target = TimeTarget(time_text="from 0:10 to 0:15")  # current time: original 10-20 s at 2x
    result = run(faster(target), "make 0:10-0:15 faster", history=two_speeds(), choice="o_faster_2")
    assert speeds(result) == [((10_000, 20_000), 4, 1)]


def test_absolute_speed_with_no_number_is_still_unsupported() -> None:
    assert code_of(Intent(op="speed", target=WholeVideo(), factor_mode="absolute")) == "UNSUPPORTED"


def test_a_group_type_narrows_and_the_hint_still_chooses_among_that_type() -> None:
    """Live 7.5 (Groq): 'put the intro back' came as hint 'the intro' + group_type cut. The type
    narrows the candidates; the content words (and the intro fallback) still pick among them."""
    assert edit("the intro", brief_edits(), group_type="cut") == "g_0002"
    history = named_history(
        ("Cut the part about cost", [cut(30_000, 37_000)]),
        ("Remove 0:10-0:20", [cut(10_000, 20_000)]),
    )
    assert edit("the cost cut", history, group_type="cut") == "g_0001"
