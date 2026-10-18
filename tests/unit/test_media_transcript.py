import dataclasses
import hashlib

import pytest
from pydantic import TypeAdapter

from app.engine.models import WordId
from app.media.transcript import Transcript, Word, word_id
from tests.fixtures.transcripts import make_words


def test_word_ids_are_positional_and_match_the_engine_pattern() -> None:
    assert word_id(1) == "w_0001"
    assert word_id(9999) == "w_9999"
    assert word_id(10000) == "w_10000"
    for position in (1, 118, 10000):
        TypeAdapter(WordId).validate_python(word_id(position))


def test_ids_must_be_the_canonical_sequence() -> None:
    words = make_words(["a", "b", "c"])
    bad = [words[0], dataclasses.replace(words[1], id="w_0003"), words[2]]

    with pytest.raises(ValueError, match="w_0002"):
        Transcript(tuple(bad))


def test_ten_thousand_and_one_words_are_valid() -> None:
    transcript = Transcript(tuple(make_words(["x"] * 10001)))

    assert transcript.words[-1].id == "w_10001"


def test_hash_is_pinned_to_the_canonical_json_of_the_words_only() -> None:
    transcript = Transcript(
        (
            Word("w_0001", "Hello", 0, 100, 0.9, "speaker_1"),
            Word("w_0002", "world.", 150, 250, 0.5, None),
        )
    )
    expected = (
        '[{"confidence":0.9,"end_ms":100,"id":"w_0001","speaker":"speaker_1",'
        '"start_ms":0,"text":"Hello"},'
        '{"confidence":0.5,"end_ms":250,"id":"w_0002","speaker":null,'
        '"start_ms":150,"text":"world."}]'
    )

    assert transcript.canonical_json() == expected
    assert transcript.sha256() == hashlib.sha256(expected.encode("utf-8")).hexdigest()


def test_hash_is_the_same_on_every_call() -> None:
    transcript = Transcript(tuple(make_words(["a", "b."])))

    assert transcript.sha256() == Transcript(tuple(make_words(["a", "b."]))).sha256()


@pytest.mark.parametrize(
    "change",
    [
        {"text": "other"},
        {"start_ms": 1},
        {"end_ms": 120},
        {"confidence": 0.1},
        {"speaker": "speaker_2"},
    ],
)
def test_hash_changes_when_any_word_field_changes(change: dict[str, object]) -> None:
    words = make_words(["a", "b."])
    changed = [dataclasses.replace(words[0], **change), words[1]]  # type: ignore[arg-type]

    assert Transcript(tuple(changed)).sha256() != Transcript(tuple(words)).sha256()


def test_non_ascii_text_is_kept_as_is() -> None:
    transcript = Transcript(tuple(make_words(["café…"])))

    assert "café…" in transcript.canonical_json()


def test_word_times_and_order_are_what_replay_takes() -> None:
    transcript = Transcript(tuple(make_words(["a", "b", "c"], dur=100, gap=50)))

    assert transcript.word_order() == ("w_0001", "w_0002", "w_0003")
    assert transcript.word_times() == {
        "w_0001": (0, 100),
        "w_0002": (150, 250),
        "w_0003": (300, 400),
    }


def test_span_returns_the_words_between_two_anchors() -> None:
    transcript = Transcript(tuple(make_words(["a", "b", "c", "d"])))

    assert [w.text for w in transcript.span("w_0002", "w_0003")] == ["b", "c"]
    with pytest.raises(KeyError):
        transcript.span("w_0002", "w_0099")
    with pytest.raises(ValueError, match="before"):
        transcript.span("w_0003", "w_0002")


# --- the non-overlap rule: words are ordered, and no word runs into the next ---------------


def test_touching_and_zero_length_words_are_allowed() -> None:
    Transcript(
        (
            Word("w_0001", "a", 0, 100, 0.9, None),
            Word("w_0002", "b", 100, 100, 0.9, None),  # starts where the last ended, zero length
            Word("w_0003", "c", 100, 200, 0.9, None),
        )
    )


@pytest.mark.parametrize(
    ("second", "reason"),
    [
        ((90, 200), "overlaps"),  # starts before the previous word ends
        ((-5, 10), "before"),  # starts before the previous word starts
    ],
)
def test_overlapping_or_unordered_words_are_rejected(second: tuple[int, int], reason: str) -> None:
    first = Word("w_0001", "a", 0, 100, 0.9, None)
    bad = Word("w_0002", "b", second[0], second[1], 0.9, None)

    with pytest.raises(ValueError, match=reason):
        Transcript((first, bad))


def test_a_word_cannot_end_before_it_starts() -> None:
    with pytest.raises(ValueError, match="ends before"):
        Transcript((Word("w_0001", "a", 100, 50, 0.9, None),))


def test_a_word_cannot_start_before_zero() -> None:
    with pytest.raises(ValueError, match="negative"):
        Transcript((Word("w_0001", "a", -1, 50, 0.9, None),))


def test_warnings_ride_along_but_are_not_part_of_identity() -> None:
    words = tuple(make_words(["a", "b."]))

    plain, warned = Transcript(words), Transcript(words, warnings=("WORD_TIMING_CLAMPED",))

    assert warned.warnings == ("WORD_TIMING_CLAMPED",)
    assert warned == plain
    assert warned.sha256() == plain.sha256()
    assert "WORD_TIMING_CLAMPED" not in warned.canonical_json()
