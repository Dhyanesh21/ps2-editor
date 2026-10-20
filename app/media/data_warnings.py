"""Warnings about the transcript's own data (O1b, O1d, ADR-0014). Pure: a transcript in, findings out.

Everything is read from the words: confidence, times and speaker labels. Nothing here acts on a
finding. The words, their times, their labels and the audio stay exactly as the provider gave
them (after the adapter's ordering trim); a session shows the findings and edits mention the
ones they touch.

  LOW_CONFIDENCE_WORD   confidence under the threshold (strict: a word AT it is fine)
  OVERLAPPING_SPEECH    two speakers' words overlapped in the provider's answer, found by the
                        adapter before its trim (Transcript.overlaps); words that only touch
                        (end == next start) never count
  POSSIBLE_LABEL_SWAP   a short run of one speaker's words between two runs of another, where
                        the sentence goes on across a join into a real turn (a run longer than
                        the short-run limit): no sentence end there and a gap no longer than a
                        breath. A heuristic: ordinary turn-taking ("right?" "Yeah." "Uh, ...")
                        ends a sentence at both joins and is not flagged.
"""

from dataclasses import dataclass

from app.media.sentences import _ends_sentence
from app.media.transcript import Transcript, Word

LOW_CONFIDENCE_WORD = "LOW_CONFIDENCE_WORD"
OVERLAPPING_SPEECH = "OVERLAPPING_SPEECH"
POSSIBLE_LABEL_SWAP = "POSSIBLE_LABEL_SWAP"


@dataclass(frozen=True)
class DataRules:
    low_confidence: float = 0.5
    swap_max_words: int = 2  # the longest run that can be a mislabelled piece of a sentence
    swap_max_gap_ms: int = 250  # a join with a longer pause is a real turn, not one sentence

    def __post_init__(self) -> None:
        if not 0.0 <= self.low_confidence <= 1.0:
            raise ValueError("low_confidence must be between 0 and 1 (a provider's confidence)")
        if self.swap_max_words < 1 or self.swap_max_gap_ms < 0:
            raise ValueError("swap_max_words must be at least 1 and swap_max_gap_ms at least 0")


@dataclass(frozen=True)
class DataWarning:
    code: str
    message: str
    word_ids: tuple[str, ...]


def _at(ms: int) -> str:
    """ms -> 'm:ss.cc' (or 'h:mm:ss.cc'), cut off, never rounded up."""
    hours, rest = divmod(ms // 1000, 3600)
    minutes, seconds = divmod(rest, 60)
    hundredths = ms % 1000 // 10
    if hours:
        return f"{hours}:{minutes:02d}:{seconds:02d}.{hundredths:02d}"
    return f"{minutes}:{seconds:02d}.{hundredths:02d}"


def _low_confidence(words: tuple[Word, ...], rules: DataRules) -> list[DataWarning]:
    return [
        DataWarning(
            LOW_CONFIDENCE_WORD,
            f"'{w.text}' at {_at(w.start_ms)} (original time): the transcript is unsure of this "
            f"word (confidence {w.confidence:.2f}, under {rules.low_confidence:.2f}).",
            (w.id,),
        )
        for w in words
        if w.confidence < rules.low_confidence
    ]


def _overlapping(transcript: Transcript) -> list[DataWarning]:
    by_id = {w.id: w for w in transcript.words}
    found = []
    for first_id, second_id, ms in transcript.overlaps:
        first, second = by_id[first_id], by_id[second_id]
        found.append(
            DataWarning(
                OVERLAPPING_SPEECH,
                f"'{first.text}' ({first.speaker}) and '{second.text}' ({second.speaker}) overlap "
                f"by {ms} ms at {_at(second.start_ms)} (original time): two people may be "
                "talking at once, so an edit here can clip either of them.",
                (first_id, second_id),
            )
        )
    return found


def _runs(words: tuple[Word, ...]) -> list[list[Word]]:
    """Consecutive words with the same speaker label."""
    runs: list[list[Word]] = []
    for word in words:
        if runs and runs[-1][0].speaker == word.speaker:
            runs[-1].append(word)
        else:
            runs.append([word])
    return runs


def _mid_sentence(left: Word, right: Word, rules: DataRules) -> bool:
    """The sentence goes on from `left` to `right`: no sentence end between them, no real pause."""
    gap = right.start_ms - left.end_ms
    return not _ends_sentence(left.text, right.text) and gap <= rules.swap_max_gap_ms


def _swaps(words: tuple[Word, ...], rules: DataRules) -> list[DataWarning]:
    runs = _runs(words)
    found = []
    for before, island, after in zip(runs, runs[1:], runs[2:], strict=False):
        speaker, around = island[0].speaker, before[0].speaker
        if speaker is None or around is None or after[0].speaker != around:
            continue
        if len(island) > rules.swap_max_words:
            continue
        # The sentence it interrupts must be a real turn of the other speaker: next to another
        # short run (say, a flagged island) there is no telling which of the two is wrong.
        joins = (before, before[-1], island[0]), (after, island[-1], after[0])
        if not any(
            len(turn) > rules.swap_max_words and _mid_sentence(left, right, rules)
            for turn, left, right in joins
        ):
            continue
        text = " ".join(w.text for w in island)
        found.append(
            DataWarning(
                POSSIBLE_LABEL_SWAP,
                f"'{text}' at {_at(island[0].start_ms)} (original time) is labelled {speaker} "
                f"in the middle of {around}'s sentence: the speaker labels may be swapped.",
                tuple(w.id for w in island),
            )
        )
    return found


def scan(transcript: Transcript, rules: DataRules) -> tuple[DataWarning, ...]:
    """Every finding, in word order (then by code). The same transcript and rules give the same
    findings every time."""
    words = transcript.words
    found = [*_low_confidence(words, rules), *_overlapping(transcript), *_swaps(words, rules)]
    return tuple(sorted(found, key=lambda w: (w.word_ids[0], w.code)))
