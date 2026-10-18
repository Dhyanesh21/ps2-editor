"""Provider-independent sentence segmentation (rule version 1).

Sentences are derived data: contiguous ranges of canonical words, tagged with the rule version
and the parameters used. Word anchors stay authoritative for editing and replay; sentence ids
serve search, display and provenance. Nothing here reads any provider's own sentence data.

Order of rules:
  1. Hard boundaries: a speaker change, or terminal punctuation (with deliberate exceptions).
  2. Bounds: a span longer than `max_words` or `max_ms` is cut at its largest pause, never
     leaving fewer than `min_words` on either side.
A pause inside an in-bounds sentence never splits it ("so... um... the thing is" stays whole).
Changing any rule or default requires a new RULE_VERSION and a new golden file.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from app.media.transcript import Transcript, Word

RULE_VERSION = "1"

_CLOSERS = "\"')]}”’»"
_OPENERS = "\"'([{“‘«"
# Never end a sentence, whatever follows.
_TITLES = frozenset({"mr", "mrs", "ms", "dr", "prof", "sr", "jr", "st"})
# End a sentence only when the next word starts with a capital letter.
_AMBIGUOUS = frozenset({"etc", "e.g", "i.e", "vs", "inc", "ltd", "co", "a.m", "p.m", "u.s"})


@dataclass(frozen=True)
class SentenceRules:
    max_words: int = 40
    max_ms: int = 15000
    min_words: int = 3

    def __post_init__(self) -> None:
        if self.min_words < 1 or self.max_ms < 1:
            raise ValueError("min_words and max_ms must be at least 1")
        if self.max_words < 2 * self.min_words:
            raise ValueError("max_words must be at least 2 x min_words so a long span can be cut")


DEFAULT_RULES = SentenceRules()


@dataclass(frozen=True)
class Sentence:
    id: str
    first_word: str
    last_word: str
    start_ms: int
    end_ms: int
    speaker: str | None


@dataclass(frozen=True)
class SentenceIndex:
    rule_version: str
    params: dict[str, int]
    transcript_sha256: str  # which transcript this was cut from; never part of that hash
    sentences: tuple[Sentence, ...]


def _starts_upper(token: str) -> bool:
    letters = token.strip().lstrip(_OPENERS)
    return bool(letters) and letters[0].isalpha() and letters[0].isupper()


def _ends_sentence(token: str, next_token: str) -> bool:
    core = token.strip().rstrip(_CLOSERS)
    if not core:
        return False
    if core.endswith(("?", "!")):
        return True
    if core.endswith(("…", "...")):
        return _starts_upper(next_token)
    if not core.endswith("."):
        return False  # decimals and money ("3.5", "$1.50") never end in a dot
    name = core.rstrip(".").lstrip(_OPENERS).lower()
    if name in _TITLES:
        return False
    if name in _AMBIGUOUS:
        return _starts_upper(next_token)
    return True


def _hard_spans(words: Sequence[Word]) -> list[tuple[int, int]]:
    """Half-open [lo, hi) ranges split at speaker changes and sentence-ending punctuation."""
    spans: list[tuple[int, int]] = []
    lo = 0
    speaker = words[0].speaker  # the last known speaker inside the current sentence
    for i in range(1, len(words)):
        cur = words[i]
        changed = cur.speaker is not None and speaker is not None and cur.speaker != speaker
        if changed or _ends_sentence(words[i - 1].text, cur.text):
            spans.append((lo, i))
            lo, speaker = i, cur.speaker
        elif cur.speaker is not None:
            speaker = cur.speaker
    spans.append((lo, len(words)))
    return spans


def _best_cut(words: Sequence[Word], lo: int, hi: int, min_words: int) -> int:
    n = hi - lo

    def key(i: int) -> tuple[int, int, int]:
        gap = max(0, words[i].start_ms - words[i - 1].end_ms)
        return (
            -gap,
            abs(2 * (i - lo) - n),
            i,
        )  # biggest pause, then nearest the middle, then first

    return min(range(lo + min_words, hi - min_words + 1), key=key)


def _bounded(
    words: Sequence[Word], lo: int, hi: int, rules: SentenceRules
) -> list[tuple[int, int]]:
    pieces: list[tuple[int, int]] = []
    stack = [(lo, hi)]
    while stack:
        a, b = stack.pop()
        within = (b - a) <= rules.max_words and words[b - 1].end_ms - words[
            a
        ].start_ms <= rules.max_ms
        if within or (b - a) < 2 * rules.min_words:  # too short to cut legally: leave it
            pieces.append((a, b))
            continue
        cut = _best_cut(words, a, b, rules.min_words)
        stack.append((cut, b))
        stack.append((a, cut))
    return pieces


def _speaker_of(words: Sequence[Word]) -> str | None:
    return next((w.speaker for w in words if w.speaker is not None), None)


def segment_sentences(words: Sequence[Word], rules: SentenceRules = DEFAULT_RULES) -> SentenceIndex:
    transcript = Transcript(tuple(words))  # also checks the ids are the canonical sequence
    ranges = (
        [piece for lo, hi in _hard_spans(words) for piece in _bounded(words, lo, hi, rules)]
        if words
        else []
    )
    sentences = tuple(
        Sentence(
            id=f"s_{n:04d}",
            first_word=words[lo].id,
            last_word=words[hi - 1].id,
            start_ms=words[lo].start_ms,
            end_ms=words[hi - 1].end_ms,
            speaker=_speaker_of(words[lo:hi]),
        )
        for n, (lo, hi) in enumerate(ranges, start=1)
    )
    return SentenceIndex(
        rule_version=RULE_VERSION,
        params={"max_words": rules.max_words, "max_ms": rules.max_ms, "min_words": rules.min_words},
        transcript_sha256=transcript.sha256(),
        sentences=sentences,
    )


def sentence_text(transcript: Transcript, sentence: Sentence) -> str:
    """Computed from the words, not stored, so it cannot disagree with them."""
    return " ".join(w.text for w in transcript.span(sentence.first_word, sentence.last_word))
