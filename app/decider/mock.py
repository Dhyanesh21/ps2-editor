"""Rule-based decider: ordinals, labels, yes/no words and a tiny synonym list. No key, no network."""

import re
from collections.abc import Sequence

from app.engine.models import Option

_YES = {"yes", "yeah", "yep", "yup", "sure", "ok", "okay", "y"}
_YES_PHRASES = ("do it", "go ahead", "please do")
_NO = {"no", "nope", "nah", "n", "cancel", "stop", "don't", "dont"}
_NO_PHRASES = ("leave it", "do not")

_ORDINALS = {
    "first": 1,
    "second": 2,
    "third": 3,
    "fourth": 4,
    "fifth": 5,
    "sixth": 6,
    "seventh": 7,
    "eighth": 8,
    "ninth": 9,
    "tenth": 10,
}
_FILLER = {"the", "one", "ones", "option", "number", "no", "please", "pick", "choose", "i", "want"}

# Words that mean the same thing for scoring; the real decider uses the LLM instead.
_SYNONYM_GROUPS = [
    {"price", "prices", "pricing", "cost", "costs", "fee", "fees", "charge", "charges", "pay"},
    {"intro", "introduction", "opening", "beginning"},
    {"outro", "ending", "conclusion", "closing"},
]


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9']+", text.lower())


def _clean(text: str) -> str:
    return " ".join(text.lower().strip().rstrip(".!?").split())


def _has_phrase(words: list[str], phrases: tuple[str, ...]) -> bool:
    joined = f" {' '.join(words)} "
    return any(f" {phrase} " in joined for phrase in phrases)


def _ordinal(word: str) -> int | None:
    """'second' -> 2, '2nd' -> 2, '2' -> 2, 'last' -> -1, anything else None."""
    if word == "last":
        return -1
    if word in _ORDINALS:
        return _ORDINALS[word]
    found = re.fullmatch(r"(\d+)(?:st|nd|rd|th)?", word)
    return int(found.group(1)) if found else None


class MockDecider:
    def yes_no(self, question: str, text: str) -> bool | None:
        words = _words(text)
        yes = bool(_YES & set(words)) or _has_phrase(words, _YES_PHRASES)
        no = bool(_NO & set(words)) or _has_phrase(words, _NO_PHRASES)
        if yes == no:  # both, or neither: not a clear answer
            return None
        return yes

    def yes_no_many(
        self, question: str, items: Sequence[tuple[str, str]]
    ) -> dict[str, bool | None]:
        """Is the [marked] phrase a filler? Yes when punctuation ends it ('[like,]', '[you know.]'):
        a pause after it. No mark: unclear. The real decider reads the sentence instead."""
        said: dict[str, bool | None] = {}
        for item_id, text in items:
            marked = re.search(r"\[([^\]]+)\]", text)
            said[item_id] = None if marked is None else marked.group(1)[-1] in ",.!?;:"
        return said

    def pick_one(self, text: str, options: Sequence[Option]) -> str | None:
        wanted = _clean(text)
        for option in options:
            if _clean(option.label) == wanted:
                return option.option_id
        words = _words(text)
        ordinals = [n for n in (_ordinal(w) for w in words) if n is not None]
        others = [w for w in words if _ordinal(w) is None]
        if len(ordinals) != 1 or any(w not in _FILLER for w in others):
            return None  # "the one with cats" names no position
        n = ordinals[0]
        position = len(options) - 1 if n == -1 else n - 1
        return options[position].option_id if 0 <= position < len(options) else None

    def score(self, query: str, candidates: Sequence[tuple[str, str]]) -> dict[str, float]:
        wanted = _words(query)
        return {cid: _score(wanted, set(_words(text))) for cid, text in candidates}


def _score(query_words: list[str], text_words: set[str]) -> float:
    best = 0.0
    for word in query_words:
        if word in text_words:
            best = max(best, 1.0)
        elif any(word in group and text_words & group for group in _SYNONYM_GROUPS):
            best = max(best, 0.8)
    return best
