"""Auto-captioning the whole video (M6, ADR-0016).

One instruction makes one EditGroup with one OpCaption (kind auto_caption) per chunk of each
transcript sentence. A chunk is at most AUTO_CAPTION_MAX_CHARS characters and spans at most
AUTO_CAPTION_MAX_MS of original time; it is anchored to its own first and last word, so it follows
cuts, speed changes, reorders and restores like any caption.

The transcripts here are built per test: each word lasts 300 ms, words start 400 ms apart, and
the next sentence starts 1000 ms after the last word of the one before, at 30 fps on the 60 s fake
source. SHORT is: hello and welcome 0-1100 ms, our pricing is simple 1800-3300 ms, thanks for
watching 4000-5100 ms.
"""

from collections.abc import Sequence
from fractions import Fraction

from app.decider import MockDecider
from app.engine.apply import Deps, SessionState, apply_instruction
from app.engine.hashing import timeline_hash
from app.engine.history import History, enabled_groups, undo
from app.engine.models import (
    Answer,
    Intent,
    OpCaption,
    ParseContext,
    ParseResult,
    SentenceView,
    TimelineCaption,
    TimeTarget,
    TranscriptView,
    WordsTarget,
    WordView,
)
from app.engine.replay import replay
from app.engine.resolver import AUTO_CAPTION_MAX_CHARS, AUTO_CAPTION_MAX_MS
from app.engine.validator import LanguageError
from app.parser.router import route
from app.parser.timeexpr import parse
from tests.fixtures.fake_transcript import source

WORD_MS = 300
STEP_MS = 400
SENTENCE_GAP_MS = 1000


def view_of(*sentences: str) -> TranscriptView:
    words: list[WordView] = []
    views: list[SentenceView] = []
    at = 0
    for s_index, text in enumerate(sentences):
        first = len(words) + 1
        for token in text.split():
            n = len(words) + 1
            words.append(
                WordView(
                    word_id=f"w_{n:04d}",
                    text=token,
                    start_ms=at,
                    end_ms=at + WORD_MS,
                    speaker="speaker_1",
                )
            )
            at += STEP_MS
        last = len(words)
        views.append(
            SentenceView(
                sentence_id=f"s_{s_index + 1:04d}",
                first_word=f"w_{first:04d}",
                last_word=f"w_{last:04d}",
                start_ms=words[first - 1].start_ms,
                end_ms=words[last - 1].end_ms,
                text=text,
            )
        )
        at += SENTENCE_GAP_MS - STEP_MS
    return TranscriptView(sha256="ef" * 32, words=tuple(words), sentences=tuple(views))


SHORT = view_of("hello and welcome", "our pricing is simple", "thanks for watching")


class NoParser:
    """Every instruction in these tests is answered by the router: the LLM is never asked."""

    def parse(self, instruction: str, context: ParseContext) -> ParseResult:
        raise LanguageError("PARSE_FAILED", f"no LLM in this test: {instruction!r}")


class ScriptedParser:
    def __init__(self, script: dict[str, ParseResult]) -> None:
        self.script = script

    def parse(self, instruction: str, context: ParseContext) -> ParseResult:
        if instruction not in self.script:
            raise LanguageError("PARSE_FAILED", "no scripted reading")
        return self.script[instruction]


def state_of(view: TranscriptView = SHORT, history: History | None = None) -> SessionState:
    return SessionState(
        source=source(),
        transcript_sha256=view.sha256,
        view=view,
        history=history if history is not None else History(),
        pending=None,
    )


def deps(script: dict[str, ParseResult] | None = None) -> Deps:
    parser = ScriptedParser(script) if script else NoParser()
    return Deps(route=route, parser=parser, decider=MockDecider(), parse_time=parse)


def say(
    state: SessionState, *instructions: str, script: dict[str, ParseResult] | None = None
) -> tuple[Answer, SessionState]:
    answer: Answer | None = None
    for instruction in instructions:
        answer, state = apply_instruction(state, instruction, deps(script))
    assert answer is not None
    return answer, state


def captions_of(state: SessionState) -> list[TimelineCaption]:
    view = state.view
    words = {w.word_id: (w.start_ms, w.end_ms) for w in view.words}
    order = [w.word_id for w in view.words]
    timeline = replay(state.source, view.sha256, words, order, enabled_groups(state.history))
    return timeline.captions


def auto_ops(answer: Answer) -> list[OpCaption]:
    return [op for op in answer.ops if isinstance(op, OpCaption) and op.kind == "auto_caption"]


def spans(ops: Sequence[OpCaption]) -> list[tuple[str, str, str]]:
    return [(op.anchor.first_word, op.anchor.last_word, op.text) for op in ops]


# ---------------- one caption per sentence, one group ----------------
def test_each_short_sentence_becomes_one_caption_in_one_group() -> None:
    answer, state = say(state_of(), "Auto-caption the video")
    assert answer.status == "applied"
    assert spans(auto_ops(answer)) == [
        ("w_0001", "w_0003", "hello and welcome"),
        ("w_0004", "w_0007", "our pricing is simple"),
        ("w_0008", "w_0010", "thanks for watching"),
    ]
    assert [op.caption_id for op in auto_ops(answer)] == ["cap_0001", "cap_0002", "cap_0003"]
    assert len(state.history.groups) == 1  # one instruction = one undo step
    assert answer.time_policy == "current_output"
    assert "Added 3 captions from the transcript" in answer.summary


def test_the_router_answers_the_common_phrasings_without_the_llm() -> None:
    for phrase in (
        "Auto-caption the video",
        "auto caption",
        "Add captions to the whole video",
        "add subtitles",
        "Caption the whole video",
        "Caption everything",
    ):
        answer, _ = say(state_of(), phrase)
        assert answer.status == "applied", phrase


def test_auto_caption_ids_follow_the_captions_already_made() -> None:
    script = {
        "Add caption Hi on welcome": ParseResult(
            intents=[Intent(op="caption", text="Hi", target=WordsTarget(quote="welcome"))]
        )
    }
    answer, _ = say(
        state_of(), "Add caption Hi on welcome", "Auto-caption the video", script=script
    )
    assert [op.caption_id for op in auto_ops(answer)] == ["cap_0002", "cap_0003", "cap_0004"]


def test_parts_of_one_instruction_get_ids_that_do_not_collide() -> None:
    script = {
        "both": ParseResult(
            intents=[
                Intent(op="auto_caption"),
                Intent(op="caption", text="Hi", target=WordsTarget(quote="welcome")),
            ]
        )
    }
    answer, _ = say(state_of(), "both", script=script)
    ids = [op.caption_id for op in answer.ops if isinstance(op, OpCaption)]
    assert ids == ["cap_0001", "cap_0002", "cap_0003", "cap_0004"]


def test_a_target_other_than_the_whole_video_is_unsupported() -> None:
    script = {
        "auto-caption the first minute": ParseResult(
            intents=[Intent(op="auto_caption", target=TimeTarget(time_text="0:00-1:00"))]
        )
    }
    answer, state = say(state_of(), "auto-caption the first minute", script=script)
    assert answer.status == "rejected" and answer.code == "UNSUPPORTED"
    assert state.history == History()


# ---------------- chunks ----------------
def test_a_long_sentence_splits_at_a_word_boundary_at_the_character_limit() -> None:
    long = " ".join(["abcdefghi"] * 12)  # 12 words of 9 letters: 119 characters
    answer, _ = say(state_of(view_of(long)), "Auto-caption the video")
    chunks = auto_ops(answer)
    assert len(chunks) == 2
    assert all(len(op.text) <= AUTO_CAPTION_MAX_CHARS for op in chunks)
    assert chunks[0].text == " ".join(["abcdefghi"] * 8)  # 8 words = 79 characters; 9 = 89
    assert spans(chunks)[0][:2] == ("w_0001", "w_0008")
    assert spans(chunks)[1][:2] == ("w_0009", "w_0012")


def test_a_slow_sentence_splits_at_the_time_limit() -> None:
    # 20 short words, 400 ms apart: the sentence spans 7900 ms but only 59 characters
    slow = " ".join(["ok"] * 20)
    answer, _ = say(state_of(view_of(slow)), "Auto-caption the video")
    chunks = auto_ops(answer)
    view = view_of(slow)
    ms = {w.word_id: (w.start_ms, w.end_ms) for w in view.words}
    for op in chunks:
        assert ms[op.anchor.last_word][1] - ms[op.anchor.first_word][0] <= AUTO_CAPTION_MAX_MS
    # 15 words span 14 * 400 + 300 = 5900 ms; a 16th would make 6300 ms
    assert [s[:2] for s in spans(chunks)] == [("w_0001", "w_0015"), ("w_0016", "w_0020")]


def test_chunks_cover_every_word_exactly_once_and_none_is_empty() -> None:
    view = view_of(" ".join(["word"] * 40), "short one", " ".join(["abcdefghijklmnop"] * 9))
    answer, _ = say(state_of(view), "Auto-caption the video")
    order = [w.word_id for w in view.words]
    covered: list[str] = []
    for op in auto_ops(answer):
        assert op.text.strip()
        covered += order[order.index(op.anchor.first_word) : order.index(op.anchor.last_word) + 1]
    assert covered == order


# ---------------- with earlier and later edits ----------------
def test_sentences_already_cut_get_hidden_captions_that_come_back_on_restore() -> None:
    # "our pricing is simple" is original 1800-3300 ms; both cut edges are in silence
    answer, state = say(state_of(), "Remove 0:01.5-0:03.5", "Auto-caption the video")
    caps = captions_of(state)
    assert [c.status for c in caps] == ["shown", "hidden", "shown"]
    assert "Added 2 captions from the transcript" in answer.summary
    assert "1 more" in answer.summary  # the hidden one is reported, not silently dropped
    first = state.history.groups[0].group_id
    _, state = say(state, "undo", "undo")  # back to nothing
    assert captions_of(state) == []
    _, state = say(state, "redo", "redo")
    assert [c.status for c in captions_of(state)] == ["shown", "hidden", "shown"]
    assert state.history.groups[0].group_id == first


def test_a_later_cut_that_hides_several_auto_captions_says_so_once() -> None:
    view = view_of("one two", "three four", "five six", "seven eight")
    _, state = say(state_of(view), "Auto-caption the video")
    # sentences 2 and 3 are original 1400-2100 ms and 2800-3500 ms
    answer, state = say(state, "Remove 0:01.2-0:03.8")
    hidden = [w for w in answer.warnings if w.code == "CAPTION_HIDDEN"]
    assert len(hidden) == 1
    assert hidden[0].message == "2 auto captions removed: their words were cut."


def test_auto_captions_follow_a_cut_and_undo_brings_back_the_same_timeline() -> None:
    _, state = say(state_of(), "Auto-caption the video")
    before = captions_of(state)
    _, cut = say(state, "Remove 0:00-0:01.5")  # the first sentence goes
    after = captions_of(cut)
    assert after[0].status == "hidden"
    assert after[1].out_in_frame is not None and before[1].out_in_frame is not None
    assert after[1].out_in_frame < before[1].out_in_frame  # moved earlier with its words
    _, back = say(cut, "undo")
    assert captions_of(back) == before


def test_undo_removes_every_auto_caption_at_once() -> None:
    _, state = say(state_of(), "Auto-caption the video")
    assert len(captions_of(state)) == 3
    state = state_of(history=undo(state.history))
    assert captions_of(state) == []


# ---------------- repeats ----------------
def test_auto_captioning_twice_is_rejected_and_changes_nothing() -> None:
    _, state = say(state_of(), "Auto-caption the video")
    answer, again = say(state, "Auto-caption the video")
    assert answer.status == "rejected" and answer.code == "ALREADY_AUTO_CAPTIONED"
    assert again.history == state.history


def test_after_an_undo_auto_captioning_is_allowed_again() -> None:
    _, state = say(state_of(), "Auto-caption the video", "undo")
    answer, state = say(state, "Auto-caption the video")
    assert answer.status == "applied"
    # ids are never reused, even from a switched-off group
    assert [op.caption_id for op in auto_ops(answer)] == ["cap_0004", "cap_0005", "cap_0006"]


# ---------------- the 0.7 s minimum ----------------
def test_the_minimum_display_stops_at_the_next_auto_caption() -> None:
    # one-word sentences: 300 ms (9 frames) each, the next one 1000 ms (30 frames) later
    view = view_of("hi", "there")
    _, state = say(state_of(view), "Auto-caption the video")
    first, second = captions_of(state)
    assert first.min_display_extended is True
    assert first.out_out_frame == 21  # 0.7 s at 30 fps, still before the next one at 30
    # now speed the gap away: at 4x "there" starts at 1000 / 4 = 250 ms, frame 7.5 -> 8
    script = {
        "speed up the start": ParseResult(
            intents=[
                Intent(
                    op="speed",
                    target=TimeTarget(time_text="0:00-0:01.4"),
                    factor=4,
                    factor_mode="absolute",
                )
            ]
        )
    }
    _, fast = say(state, "speed up the start", script=script)
    first, second = captions_of(fast)
    assert second.out_in_frame is not None and first.out_out_frame is not None
    assert first.out_out_frame <= second.out_in_frame  # never two auto captions at once


def test_the_same_history_gives_the_same_timeline_hash() -> None:
    _, state = say(state_of(), "Auto-caption the video", "Remove 0:01.5-0:03.5")
    view = state.view
    words = {w.word_id: (w.start_ms, w.end_ms) for w in view.words}
    order = [w.word_id for w in view.words]
    hashes = {
        timeline_hash(
            replay(state.source, view.sha256, words, order, enabled_groups(state.history))
        )
        for _ in range(3)
    }
    assert len(hashes) == 1
    assert Fraction(state.source.fps.num, state.source.fps.den) == 30
