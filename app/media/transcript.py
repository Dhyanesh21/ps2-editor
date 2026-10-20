"""The canonical transcript: the one shape every speech-to-text provider is mapped into.

Identity (`sha256`) covers the words only. Sentences are derived data (app/media/sentences.py)
and never feed this hash, so changing a segmentation rule cannot change a transcript's identity.

A Transcript is always well ordered: words start in order, none runs into the next, and none
ends before it starts. Provider adapters repair what a provider got wrong before building one,
so consumers (cuts, captions, mutes) can rely on this.
"""

import hashlib
import json
from dataclasses import dataclass, field


def word_id(position: int) -> str:
    """1-based position -> 'w_0001'. Matches the engine's WordId pattern, which allows 5+ digits."""
    return f"w_{position:04d}"


@dataclass(frozen=True)
class Word:
    id: str
    text: str  # as the provider wrote it, punctuation included ("channel.")
    start_ms: int
    end_ms: int
    confidence: float
    speaker: str | None  # "speaker_1", "speaker_2", ... or None when unknown


@dataclass(frozen=True)
class SttSource:
    """Which speech-to-text model made a transcript, as the provider reported it (I9)."""

    provider: str
    model: str
    version: str


@dataclass(frozen=True)
class Transcript:
    words: tuple[Word, ...]
    # Notes from the adapter (for example that timings were trimmed). Not part of identity.
    warnings: tuple[str, ...] = field(default=(), compare=False)
    # Which model made it. Not part of identity either: the same words are the same transcript.
    source: SttSource | None = field(default=None, compare=False)
    # (word id, next word id, ms) where two speakers' words overlapped in the provider's answer,
    # found before the trim that keeps the words well ordered (O1d). Not part of identity.
    overlaps: tuple[tuple[str, str, int], ...] = field(default=(), compare=False)

    def __post_init__(self) -> None:
        previous: Word | None = None
        for position, word in enumerate(self.words, start=1):
            if word.id != word_id(position):
                raise ValueError(f"word {position} must have id {word_id(position)}, got {word.id}")
            if previous is not None:
                if word.start_ms < previous.start_ms:
                    raise ValueError(f"word {word.id} starts before the previous word starts")
                if word.start_ms < previous.end_ms:
                    raise ValueError(f"word {previous.id} overlaps the next word {word.id}")
            if word.end_ms < word.start_ms:
                raise ValueError(f"word {word.id} ends before it starts")
            if word.start_ms < 0:
                raise ValueError(f"word {word.id} starts at a negative time")
            previous = word

    def canonical_json(self) -> str:
        """Sorted keys, no spaces, non-ASCII kept: the same recipe as the timeline hash."""
        return json.dumps(
            [
                {
                    "id": w.id,
                    "text": w.text,
                    "start_ms": w.start_ms,
                    "end_ms": w.end_ms,
                    "confidence": w.confidence,
                    "speaker": w.speaker,
                }
                for w in self.words
            ],
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        )

    def sha256(self) -> str:
        return hashlib.sha256(self.canonical_json().encode("utf-8")).hexdigest()

    def word_times(self) -> dict[str, tuple[int, int]]:
        """The `words` mapping that replay takes."""
        return {w.id: (w.start_ms, w.end_ms) for w in self.words}

    def word_order(self) -> tuple[str, ...]:
        return tuple(w.id for w in self.words)

    def _position(self, wid: str) -> int:
        position = int(wid[2:]) - 1 if wid.startswith("w_") and wid[2:].isdigit() else -1
        if not 0 <= position < len(self.words) or wid != word_id(position + 1):
            raise KeyError(wid)
        return position

    def span(self, first_word: str, last_word: str) -> tuple[Word, ...]:
        first, last = self._position(first_word), self._position(last_word)
        if last < first:
            raise ValueError(f"last word {last_word} is before first word {first_word}")
        return self.words[first : last + 1]
