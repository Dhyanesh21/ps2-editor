import dataclasses
import itertools
import json
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import ValidationError

from app.engine.models import WordAnchor
from app.media.sentences import (
    RULE_VERSION,
    Sentence,
    SentenceIndex,
    SentenceRules,
    segment_sentences,
    sentence_text,
)
from app.media.transcript import Transcript, Word
from tests.fixtures.transcripts import make_words, words_from_text

GOLDEN = Path(__file__).resolve().parents[1] / "fixtures" / "sentences_golden_v1.json"


def texts(words: list[Word]) -> list[str]:
    index = segment_sentences(words)
    transcript = Transcript(tuple(words))
    return [sentence_text(transcript, s) for s in index.sentences]


def positions(index: SentenceIndex) -> list[tuple[int, int]]:
    return [(int(s.first_word[2:]) - 1, int(s.last_word[2:]) - 1) for s in index.sentences]


# --- punctuation is the primary signal -----------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Hello there. How are you? Fine!", ["Hello there.", "How are you?", "Fine!"]),
        ('He said "stop." Then left.', ['He said "stop."', "Then left."]),
        ("(See above.) Next one.", ["(See above.)", "Next one."]),
        ("Really?! No way!!!", ["Really?!", "No way!!!"]),
        ("Hello . World", ["Hello .", "World"]),  # a lone punctuation token ends the sentence
        ("no punctuation here at all", ["no punctuation here at all"]),
    ],
)
def test_sentences_end_at_terminal_punctuation(text: str, expected: list[str]) -> None:
    assert texts(words_from_text(text)) == expected


# --- abbreviations, decimals and other deliberate non-boundaries ---------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Dr. Smith arrived. Go.", ["Dr. Smith arrived.", "Go."]),
        ("Mr. and Mrs. Jones left.", ["Mr. and Mrs. Jones left."]),
        ("Use tools, e.g. hammers. Done.", ["Use tools, e.g. hammers.", "Done."]),
        ("I like fruit, etc. We left.", ["I like fruit, etc.", "We left."]),
        ("I like fruit, etc. and veg. Ok.", ["I like fruit, etc. and veg.", "Ok."]),
        ("We met at 5 p.m. yesterday. Fine.", ["We met at 5 p.m. yesterday.", "Fine."]),
        ("We met at 5 p.m. Then left.", ["We met at 5 p.m.", "Then left."]),
        ("Made in the U.S. today. Ok.", ["Made in the U.S. today.", "Ok."]),
        ("It is 3.5 miles. Go.", ["It is 3.5 miles.", "Go."]),
        ("It costs $1.50 today. Ok.", ["It costs $1.50 today.", "Ok."]),
        ("It rose 3.5. Then fell.", ["It rose 3.5.", "Then fell."]),
        ("Wait... what happened", ["Wait... what happened"]),
        ("Wait... What happened", ["Wait...", "What happened"]),
        ("Wait… what happened", ["Wait… what happened"]),
        ("Wait… What happened", ["Wait…", "What happened"]),
    ],
)
def test_deliberate_non_boundaries(text: str, expected: list[str]) -> None:
    assert texts(words_from_text(text)) == expected


def test_known_limit_initials_split_a_name() -> None:
    # Pinned on purpose: v1 cannot tell "J." from the end of a sentence. Changing this means a
    # new rule_version.
    assert texts(words_from_text("J. K. Rowling wrote it.")) == ["J.", "K.", "Rowling wrote it."]


def test_known_limit_ambiguous_abbreviation_before_a_capital_ends_the_sentence() -> None:
    assert texts(words_from_text("Made in the U.S. Army bases.")) == [
        "Made in the U.S.",
        "Army bases.",
    ]


def test_tokens_with_spaces_or_no_text_are_never_dropped() -> None:
    words = make_words(["Hi. ", "", "there.", "  "])

    assert segment_sentences(words).sentences[0].first_word == "w_0001"
    assert positions(segment_sentences(words))[-1][1] == 3  # the last (blank) word is covered


# --- speaker changes -----------------------------------------------------------------------


def test_a_speaker_change_always_splits() -> None:
    words = make_words([("one", "speaker_1")] * 4 + [("two", "speaker_2")] * 4)

    index = segment_sentences(words)

    assert positions(index) == [(0, 3), (4, 7)]
    assert [s.speaker for s in index.sentences] == ["speaker_1", "speaker_2"]


def test_unknown_speakers_never_split_by_themselves() -> None:
    words = make_words([("a", "speaker_1"), ("b", None), ("c", "speaker_1")])

    assert positions(segment_sentences(words)) == [(0, 2)]


def test_a_change_is_still_seen_across_an_unknown_speaker_word() -> None:
    words = make_words([("a", "speaker_1"), ("b", None), ("c", "speaker_2")])

    assert positions(segment_sentences(words)) == [(0, 1), (2, 2)]


def test_all_unknown_speakers_give_none() -> None:
    assert segment_sentences(make_words(["a", "b"], speaker=None)).sentences[0].speaker is None


def test_known_limit_a_backchannel_splits_the_main_speakers_sentence() -> None:
    words = make_words(
        [("so", "speaker_1")] * 5 + [("mhmm", "speaker_2")] + [("then", "speaker_1")] * 5
    )

    assert positions(segment_sentences(words)) == [(0, 4), (5, 5), (6, 10)]


# --- long speech without punctuation -------------------------------------------------------


def test_contiguous_words_with_no_punctuation_are_halved_until_they_fit() -> None:
    words = make_words(["w"] * 100, gap=0)

    assert positions(segment_sentences(words)) == [(0, 24), (25, 49), (50, 74), (75, 99)]


def test_the_split_goes_at_the_largest_pause() -> None:
    spec = [("w", "speaker_1", 0)] * 50
    spec[30] = ("w", "speaker_1", 2000)  # a 2 s pause before word index 30
    words = make_words(spec)

    assert positions(segment_sentences(words)) == [(0, 29), (30, 49)]


def test_the_minimum_length_keeps_splits_away_from_the_edges() -> None:
    spec: list[tuple[str, str | None, int]] = [("w", "speaker_1", 0)] * 41
    spec[1] = ("w", "speaker_1", 5000)  # the biggest gap, but it would leave a 1-word piece
    spec[10] = ("w", "speaker_1", 500)
    words = make_words(spec)

    index = segment_sentences(words)

    assert positions(index)[0] == (0, 9)
    assert all(last - first + 1 >= 3 for first, last in positions(index))


def test_duration_also_bounds_a_sentence() -> None:
    words = make_words(["w"] * 20, dur=1000, gap=0)  # 20 s without a word-count problem

    index = segment_sentences(words)

    assert positions(index) == [(0, 9), (10, 19)]
    assert all(s.end_ms - s.start_ms <= 15000 for s in index.sentences)


def test_a_span_too_short_to_split_is_left_alone_even_if_slow() -> None:
    # 5 words (fewer than 2 x min_words) lasting 50 s: there is no legal place to cut.
    words = make_words(["w"] * 5, dur=10000, gap=0)

    assert positions(segment_sentences(words)) == [(0, 4)]


def test_a_whole_unpunctuated_talk_stays_within_bounds() -> None:
    words = make_words(["w"] * 600, dur=300, gap=100)

    index = segment_sentences(words)

    assert all(last - first + 1 <= 40 for first, last in positions(index))
    assert all(s.end_ms - s.start_ms <= 15000 for s in index.sentences)


def test_a_long_pause_inside_a_punctuated_sentence_does_not_split_it() -> None:
    spec: list[tuple[str, str | None, int]] = [("so", "speaker_1", 50)] * 12
    spec[6] = ("um", "speaker_1", 5000)
    spec[-1] = ("done.", "speaker_1", 50)

    assert positions(segment_sentences(make_words(spec))) == [(0, 11)]


# --- rules, versioning and identity ---------------------------------------------------------


def test_params_and_version_are_recorded_so_an_index_can_be_reproduced() -> None:
    default = segment_sentences(make_words(["a", "b."]))
    custom = segment_sentences(
        make_words(["a", "b."]), SentenceRules(max_words=10, max_ms=5000, min_words=2)
    )

    assert default.rule_version == RULE_VERSION == "1"
    assert default.params == {"max_words": 40, "max_ms": 15000, "min_words": 3}
    assert custom.params == {"max_words": 10, "max_ms": 5000, "min_words": 2}


@pytest.mark.parametrize(
    "bad",
    [
        {"max_words": 0},
        {"min_words": 0},
        {"max_ms": 0},
        {"max_words": 5, "min_words": 3},  # max_words must allow two legal pieces
    ],
)
def test_invalid_rules_are_rejected(bad: dict[str, int]) -> None:
    with pytest.raises(ValueError):
        SentenceRules(**bad)


def test_the_transcript_hash_does_not_depend_on_segmentation() -> None:
    words = make_words(["w"] * 100, gap=0)
    transcript = Transcript(tuple(words))
    before = transcript.sha256()

    coarse = segment_sentences(words, SentenceRules(max_words=100, max_ms=60000))
    fine = segment_sentences(words, SentenceRules(max_words=10, min_words=2))

    assert len(coarse.sentences) != len(fine.sentences)
    assert transcript.sha256() == before
    assert coarse.transcript_sha256 == fine.transcript_sha256 == before


def test_empty_input_gives_an_empty_index() -> None:
    index = segment_sentences([])

    assert index.sentences == ()
    assert index.transcript_sha256 == Transcript(()).sha256()


def test_ids_and_boundaries_are_deterministic() -> None:
    words = make_words(["w"] * 100, gap=0)

    first, second = segment_sentences(words), segment_sentences(words)

    assert first == second
    assert [s.id for s in first.sentences] == ["s_0001", "s_0002", "s_0003", "s_0004"]


def test_golden_file_pins_version_1_behaviour() -> None:
    doc = json.loads(GOLDEN.read_text())
    words = [Word(**w) for w in doc["words"]]

    index = segment_sentences(words)

    assert index.rule_version == doc["rule_version"] == "1"
    assert index.params == doc["params"]
    assert [dataclasses.asdict(s) for s in index.sentences] == doc["sentences"]


# --- anchors stay authoritative for editing -------------------------------------------------


def test_every_sentence_is_a_valid_word_anchor_with_matching_times() -> None:
    words = make_words(["Hello", "there.", "How", "are", "you?"])
    transcript = Transcript(tuple(words))
    times = transcript.word_times()

    for sentence in segment_sentences(words).sentences:
        WordAnchor(first_word=sentence.first_word, last_word=sentence.last_word)  # validates
        assert times[sentence.first_word][0] == sentence.start_ms
        assert times[sentence.last_word][1] == sentence.end_ms


def test_an_invalid_anchor_would_be_rejected_by_the_engine_model() -> None:
    with pytest.raises(ValidationError):
        WordAnchor(first_word="s_0001", last_word="w_0002")  # a sentence id is not a word id


def test_sentence_text_joins_the_words_of_the_range() -> None:
    words = make_words(["Hello", "there.", "Bye."])
    transcript = Transcript(tuple(words))
    sentence = segment_sentences(words).sentences[0]

    assert isinstance(sentence, Sentence)
    assert sentence_text(transcript, sentence) == "Hello there."


# --- invariants over random transcripts -----------------------------------------------------

TOKENS = [
    "hello", "world.", "Dr.", "e.g.", "etc.", "U.S.", "p.m.", "Really?", "stop!", "3.5",
    "$1.50", "...", "…", "The", "and", "I", "(ok.)", '"no."', "um", "uh", ".", "",
]  # fmt: skip
SPEAKERS = [None, "speaker_1", "speaker_2"]


@st.composite
def transcripts_and_rules(draw: st.DrawFn) -> tuple[list[Word], SentenceRules]:
    items = draw(
        st.lists(
            st.tuples(
                st.sampled_from(TOKENS),
                st.sampled_from(SPEAKERS),
                st.integers(0, 3000),
                st.integers(1, 2000),
            ),
            max_size=150,
        )
    )
    words: list[Word] = []
    cursor = 0
    for position, (text, speaker, gap, dur) in enumerate(items, start=1):
        start = cursor + (gap if position > 1 else 0)
        words.append(Word(f"w_{position:04d}", text, start, start + dur, 0.9, speaker))
        cursor = start + dur
    min_words = draw(st.integers(1, 3))
    rules = SentenceRules(
        max_words=draw(st.integers(2 * min_words, 60)),
        max_ms=draw(st.integers(1000, 20000)),
        min_words=min_words,
    )
    return words, rules


@settings(max_examples=300, deadline=None)
@given(transcripts_and_rules())
def test_invariants_hold_for_any_transcript(data: tuple[list[Word], SentenceRules]) -> None:
    words, rules = data
    index = segment_sentences(words, rules)
    spans = positions(index)

    # every word is in exactly one sentence, in order, with no gaps or overlaps
    if not words:
        assert spans == []
    else:
        assert spans[0][0] == 0
        assert spans[-1][1] == len(words) - 1
    assert all(b[0] == a[1] + 1 for a, b in itertools.pairwise(spans))
    for sentence, (first, last) in zip(index.sentences, spans, strict=True):
        assert first <= last  # never empty
        assert sentence.start_ms == words[first].start_ms
        assert sentence.end_ms == words[last].end_ms
        known = {w.speaker for w in words[first : last + 1] if w.speaker is not None}
        assert len(known) <= 1
        assert sentence.speaker == (next(iter(known)) if known else None)
        length = last - first + 1
        assert length <= rules.max_words
        assert sentence.end_ms - sentence.start_ms <= rules.max_ms or length < 2 * rules.min_words
    assert [s.id for s in index.sentences] == [f"s_{n:04d}" for n in range(1, len(spans) + 1)]
    assert segment_sentences(words, rules) == index
