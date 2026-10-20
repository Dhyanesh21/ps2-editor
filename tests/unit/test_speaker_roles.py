"""Speaker-aware edits (A4): "speaker 1 is the host", then "remove everything the guest says about
their old job". On the SYNTHETIC 2-speaker interview in tests/fixtures/two_speakers.py.

Roles are an edit like any other (an OpRole group), so undo and restore switch them. The topic is
found by 7.1's search (word hits + meaning scores), never by a topic string in our code; the
speaker only filters. The host's question just before the guest's answer is asked about, never
cut silently.
"""

from collections.abc import Mapping
from fractions import Fraction

import pytest

from app.decider import MockDecider
from app.engine.apply import Deps, SessionState, apply_instruction
from app.engine.hashing import timeline_hash
from app.engine.history import History, add_group, undo
from app.engine.models import (
    Answer,
    Clarification,
    Intent,
    OpCut,
    OpMute,
    OpRole,
    ParseContext,
    ParseResult,
    Provenance,
    SentenceView,
    TopicTarget,
    TranscriptView,
    WordView,
)
from app.engine.replay import replay
from app.engine.resolver import resolve_intent, speaker_roles
from app.engine.validator import LanguageError
from app.parser.router import route
from app.parser.timeexpr import parse
from tests.fixtures.fake_transcript import source
from tests.fixtures.two_speakers import VIEW2, sentence, timeline2, words_of

HOST, GUEST = "speaker_1", "speaker_2"
ROLES = "Speaker 1 is the host and speaker 2 is the guest"


def role(speaker: str, name: str) -> OpRole:
    return OpRole(speaker=speaker, role=name, why=Provenance(instruction="roles"))  # type: ignore[arg-type]


def with_roles() -> History:
    return add_group(History(), ROLES, [role(HOST, "host"), role(GUEST, "guest")])


def resolve(
    target: TopicTarget,
    history: History | None = None,
    *,
    op: str = "cut",
    choice: str | None = None,
    scores: Mapping[str, float] | None = None,
) -> list[object] | Clarification:
    history = history if history is not None else with_roles()
    return resolve_intent(  # type: ignore[return-value]
        Intent(op=op, target=target),  # type: ignore[arg-type]
        instruction="remove everything the guest says about their old job",
        part_index=0,
        timeline=timeline2(history),
        view=VIEW2,
        history=history,
        parse_time=parse,
        choice=choice,
        scores=scores,
        scored_by="embed",
    )


def guest_old_job(**kw: object) -> TopicTarget:
    return TopicTarget(query="old job", speaker="guest", scope="all", **kw)  # type: ignore[arg-type]


def cut_pieces(result: object) -> list[tuple[int, int]]:
    assert isinstance(result, list), result
    assert all(isinstance(op, OpCut) for op in result)
    return [op.src_ms for op in result]


def speakers_cut(pieces: list[tuple[int, int]]) -> set[str]:
    """The speaker of every word a piece overlaps."""
    return {
        w.speaker or "" for w in VIEW2.words for a, b in pieces if w.start_ms < b and a < w.end_ms
    }


def covers(pieces: list[tuple[int, int]], n: int) -> bool:
    return all(any(a <= w.start_ms and w.end_ms <= b for a, b in pieces) for w in words_of(n))


# meaning scores as MiniLM would give them for "his previous employment": the two answers score
# high and so does the host's own 'job' line, which the speaker filter must still leave alone
PARAPHRASE_SCORES = {
    "s_0003": 0.38,
    "s_0004": 0.45,
    "s_0005": 0.52,
    "s_0006": 0.40,
    "s_0007": 0.05,
}


# ---------------- roles are stored like any edit ----------------
def test_roles_are_read_from_the_history() -> None:
    assert speaker_roles(with_roles()) == {"host": HOST, "guest": GUEST}
    assert speaker_roles(History()) == {}


def test_undo_takes_the_roles_away() -> None:
    assert speaker_roles(undo(with_roles())) == {}


def test_the_later_assignment_wins_and_a_speaker_has_one_role() -> None:
    history = add_group(with_roles(), "Speaker 2 is the host", [role(GUEST, "host")])
    assert speaker_roles(history) == {"host": GUEST}  # speaker_1 is no longer host, nobody guest


def test_assign_role_resolves_to_an_op_role() -> None:
    result = resolve_intent(
        Intent(op="assign_role", role_speaker=GUEST, role="guest"),  # type: ignore[call-arg]
        instruction="speaker 2 is the guest",
        part_index=0,
        timeline=timeline2(History()),
        view=VIEW2,
        history=History(),
        parse_time=parse,
    )
    assert isinstance(result, list)
    (op,) = result
    assert isinstance(op, OpRole)
    assert (op.speaker, op.role) == (GUEST, "guest")
    assert op.why.instruction == "speaker 2 is the guest"


def test_an_unknown_speaker_is_nothing_to_target_and_lists_the_speakers() -> None:
    with pytest.raises(LanguageError) as error:
        resolve_intent(
            Intent(op="assign_role", role_speaker="speaker_7", role="guest"),  # type: ignore[call-arg]
            instruction="speaker 7 is the guest",
            part_index=0,
            timeline=timeline2(History()),
            view=VIEW2,
            history=History(),
            parse_time=parse,
        )
    assert error.value.code == "NOTHING_TO_TARGET"
    assert "speaker_1" in error.value.message and "speaker_2" in error.value.message


def test_without_roles_the_guest_is_refused_with_a_hint() -> None:
    with pytest.raises(LanguageError) as error:
        resolve(guest_old_job(), History())
    assert error.value.code == "UNSUPPORTED"
    assert "is the guest" in error.value.message  # tells the user how to say it


# ---------------- "remove everything the guest says about their old job" ----------------
def test_the_hosts_lead_in_question_is_asked_about() -> None:
    result = resolve(guest_old_job())
    assert isinstance(result, Clarification)
    ids = [o.option_id for o in result.options]
    assert ids == ["o_guest_only", "o_with_lead_in"]
    assert result.options[0].label == "Only the guest's lines"
    assert "So what did you do at your old job?" in result.options[1].label


def test_only_the_guests_lines_cuts_no_host_word() -> None:
    pieces = cut_pieces(resolve(guest_old_job(), choice="o_guest_only"))
    assert speakers_cut(pieces) == {GUEST}
    assert covers(pieces, 4)


def test_with_the_lead_in_the_hosts_question_goes_too() -> None:
    pieces = cut_pieces(resolve(guest_old_job(), choice="o_with_lead_in"))
    assert speakers_cut(pieces) == {HOST, GUEST}
    assert covers(pieces, 3) and covers(pieces, 4)
    assert not covers(pieces, 6)  # the host's unrelated 'Great job' line stays


def test_a_paraphrase_finds_the_same_lines_by_meaning() -> None:
    # "his previous employment" shares no word with any sentence: only the scores find them
    target = TopicTarget(query="his previous employment", speaker="guest", scope="all")
    asked = resolve(target, scores=PARAPHRASE_SCORES)
    assert isinstance(asked, Clarification)  # the host's question scores too: it is a lead-in
    pieces = cut_pieces(resolve(target, choice="o_guest_only", scores=PARAPHRASE_SCORES))
    assert covers(pieces, 4) and covers(pieces, 5)
    assert speakers_cut(pieces) == {GUEST}
    assert not covers(pieces, 7)  # under the floor


def test_the_hosts_job_line_is_never_cut_even_when_it_scores() -> None:
    target = TopicTarget(query="his previous employment", speaker="guest", scope="all")
    pieces = cut_pieces(resolve(target, choice="o_with_lead_in", scores=PARAPHRASE_SCORES))
    assert not any(a < sentence(6).end_ms and sentence(6).start_ms < b for a, b in pieces)


def test_everything_never_asks_which_one() -> None:
    # two guest sentences match and the host's question just before is NOT about the topic by
    # these scores: no lead-in, so both are cut straight away, with no "which one"
    target = TopicTarget(query="his previous employment", speaker="guest", scope="all")
    scores = {"s_0004": 0.45, "s_0005": 0.52}
    pieces = cut_pieces(resolve(target, scores=scores))
    assert covers(pieces, 4) and covers(pieces, 5)
    assert speakers_cut(pieces) == {GUEST}


def test_a_host_line_about_the_topic_is_no_lead_in_without_a_question() -> None:
    # AMI: the host's own dog story comes just before the guest's "see a dog in there." It is
    # about the topic but asks nothing, so it is not a lead-in (7.6, chosen after the live data)
    target = TopicTarget(query="dog", speaker="guest", scope="all")
    pieces = cut_pieces(resolve(target, scores={"s_0006": 0.5}))  # "Great job on the demo..."
    assert covers(pieces, 7)
    assert speakers_cut(pieces) == {GUEST}


def test_no_lead_in_no_question() -> None:
    # the dog line follows the host's "Great job on the demo by the way." : no topic, no '?'
    target = TopicTarget(query="dog", speaker="guest", scope="all")
    pieces = cut_pieces(resolve(target))
    assert covers(pieces, 7)
    assert speakers_cut(pieces) == {GUEST}


def test_one_answer_sentences_in_a_row_are_cut_as_one_piece() -> None:
    target = TopicTarget(query="his previous employment", speaker="guest", scope="all")
    pieces = cut_pieces(resolve(target, choice="o_guest_only", scores=PARAPHRASE_SCORES))
    # s_0004 and s_0005 touch (no other word between): the pause between them goes too
    assert len(pieces) == 1


def test_without_everything_it_asks_which_one_as_before() -> None:
    target = TopicTarget(query="his previous employment", speaker="guest")
    result = resolve(target, scores=PARAPHRASE_SCORES)
    assert isinstance(result, Clarification)
    assert len(result.options) == 2  # s_0004 and s_0005: the guest's only, the host's left out
    assert all("o_guest_only" != o.option_id for o in result.options)


def test_an_explicit_speaker_needs_no_roles() -> None:
    target = TopicTarget(query="old job", speaker=GUEST, scope="all")
    pieces = cut_pieces(resolve(target, History()))  # no roles: no lead-in can be named
    assert speakers_cut(pieces) == {GUEST}


def test_a_speaker_scoped_mute_never_asks_about_a_lead_in() -> None:
    target = TopicTarget(query="dog", speaker="guest", scope="all")
    scores = {"s_0002": 0.4, "s_0007": 0.3}  # two guest runs with host lines between them
    result = resolve(target, op="mute", scores=scores)
    assert isinstance(result, list)
    assert len(result) == 2  # one mute per run: never one span over the host's words between
    by_id = {w.word_id: w for w in VIEW2.words}
    for op in result:
        assert isinstance(op, OpMute)
        assert by_id[op.anchor.first_word].speaker == by_id[op.anchor.last_word].speaker == GUEST


def test_the_why_names_the_speaker_and_how_each_sentence_was_found() -> None:
    target = TopicTarget(query="old job", speaker="guest", scope="all")
    result = resolve(target, choice="o_guest_only", scores=PARAPHRASE_SCORES)
    assert isinstance(result, list)
    decided = result[0].why.decided_by  # type: ignore[attr-defined]
    assert decided.startswith("speaker:guest=speaker_2")
    assert "s_0004=word" in decided and "s_0005=embed.score=0.52" in decided
    assert decided.endswith("answer=o_guest_only")


# ---------------- the router and the whole pipeline ----------------
def test_the_router_reads_a_role_instruction() -> None:
    parsed = route(ROLES)
    assert parsed is not None
    assert [(i.op, i.role_speaker, i.role) for i in parsed.intents] == [
        ("assign_role", HOST, "host"),
        ("assign_role", GUEST, "guest"),
    ]
    one = route("Speaker 2 is the guest.")
    assert one is not None and one.intents[0].role_speaker == GUEST


@pytest.mark.parametrize("text", ["speaker 1 is the boss", "speaker one is the host", "the host"])
def test_other_role_wordings_go_to_the_llm(text: str) -> None:
    assert route(text) is None


class Scripted:
    def __init__(self, script: dict[str, ParseResult]) -> None:
        self.script = script

    def parse(self, instruction: str, context: ParseContext) -> ParseResult:
        return self.script[instruction]


REMOVE = "Remove everything the guest says about their old job"
DEPS = Deps(
    route=route,
    parser=Scripted({REMOVE: ParseResult(intents=[Intent(op="cut", target=guest_old_job())])}),
    decider=MockDecider(),
    parse_time=parse,
)


def say(state: SessionState, text: str) -> tuple[Answer, SessionState]:
    return apply_instruction(state, text, DEPS)


def test_roles_then_the_guests_lines_end_to_end() -> None:
    state = SessionState(
        source=source(), transcript_sha256=VIEW2.sha256, view=VIEW2, history=History(), pending=None
    )
    before = timeline2(History())

    answer, state = say(state, ROLES)
    assert answer.status == "applied"
    assert answer.summary == "Speaker 1 is now the host. Speaker 2 is now the guest."
    after = timeline2(state.history)
    assert (after.segments, after.duration) == (before.segments, before.duration)  # no frame moves
    assert answer.timeline_hash == timeline_hash(after)  # the hash still lists the role group
    assert len(state.history.groups) == 1

    answer, state = say(state, REMOVE)
    assert answer.status == "needs_clarification"
    assert answer.question is not None
    assert answer.question.options[0].label == "Only the guest's lines"

    answer, state = say(state, "Only the guest's lines")
    assert answer.status == "applied"
    assert "the guest's (speaker_2) sentences about 'old job'" in answer.summary
    pieces = [op.src_ms for op in answer.ops if isinstance(op, OpCut)]
    assert speakers_cut(pieces) == {GUEST}

    answer, state = say(state, "undo")
    answer, state = say(state, "undo")
    assert speaker_roles(state.history) == {}  # the roles were one undo step of their own


# ---------------- a speaker-only cut never reaches into another speaker's word ----------------
def _touching_view() -> TranscriptView:
    """AMI 378 s in miniature: the host's 'I' touches the guest's sentence on both sides."""
    spec = [
        ("w_0001", "I", 0, 495, HOST),
        ("w_0002", "see", 495, 700, GUEST),
        ("w_0003", "a", 700, 800, GUEST),
        ("w_0004", "dog.", 800, 1030, GUEST),
        ("w_0005", "Do", 1030, 1300, HOST),
    ]
    words = tuple(
        WordView(word_id=i, text=t, start_ms=a, end_ms=b, speaker=sp) for i, t, a, b, sp in spec
    )
    sentences = (
        SentenceView(sentence_id="s_0001", first_word="w_0001", last_word="w_0001",
                     start_ms=0, end_ms=495, text="I"),
        SentenceView(sentence_id="s_0002", first_word="w_0002", last_word="w_0004",
                     start_ms=495, end_ms=1030, text="see a dog."),
        SentenceView(sentence_id="s_0003", first_word="w_0005", last_word="w_0005",
                     start_ms=1030, end_ms=1300, text="Do"),
    )  # fmt: skip
    return TranscriptView(sha256="aa" * 32, words=words, sentences=sentences)


def test_frame_edges_step_inward_rather_than_into_the_other_speakers_word() -> None:
    view = _touching_view()
    fps = Fraction(25)  # 40 ms frames: 495 -> nearest frame 480 (inside 'I'), 1030 -> 1040
    words = {w.word_id: (w.start_ms, w.end_ms) for w in view.words}
    timeline = replay(source(fps), view.sha256, words, [w.word_id for w in view.words], [])
    result = resolve_intent(
        Intent(op="cut", target=TopicTarget(query="dog", speaker=GUEST, scope="all")),
        instruction="remove everything speaker 2 says about the dog",
        part_index=0,
        timeline=timeline,
        view=view,
        history=History(),
        parse_time=parse,
    )
    (piece,) = cut_pieces(result)
    assert piece == (520, 1000)  # the frames just inside the guest's words, never 480 or 1040
