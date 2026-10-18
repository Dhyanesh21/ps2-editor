"""The canonical transcript: the one shape every speech-to-text provider is mapped into.

Identity (`sha256`) covers the words only. Sentences are derived data (app/media/sentences.py)
and never feed this hash, so changing a segmentation rule cannot change a transcript's identity.
"""

import hashlib
import json
from dataclasses import dataclass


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
class Transcript:
    words: tuple[Word, ...]

    def __post_init__(self) -> None:
        for position, word in enumerate(self.words, start=1):
            if word.id != word_id(position):
                raise ValueError(f"word {position} must have id {word_id(position)}, got {word.id}")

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
