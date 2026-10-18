"""Rule fast path: the few commands that need no LLM.

`route` answers only when the WHOLE instruction is one of these simple shapes:
  undo | redo | render           (with an optional "that" / "it")
  cut|remove|delete A-B          (A and B are clock times: 0:30-0:40, from 1:00 to 1:30)
  mute A to B
Anything with more words (or more than one part) returns None and goes to the LLM, so a half
understood sentence is never acted on. Time phrases are copied into the Intent as text; they are
turned into milliseconds later, by timeexpr, in the resolver.
"""

import re

from app.engine.models import Intent, ParseResult, TimeTarget
from app.parser import timeexpr

_SIMPLE = {
    "undo": "undo",
    "undo that": "undo",
    "redo": "redo",
    "redo that": "redo",
    "render": "render",
    "render it": "render",
    "export": "render",
}

# Two clock times joined by a dash or a word, optionally led by from/between.
_RANGE = re.compile(
    rf"^(?:(?:from|between)\s+)?{timeexpr.CLOCK}\s*(?:-|to|and|until|till)\s*{timeexpr.CLOCK}$"
)
_VERBS = {"cut": "cut", "remove": "cut", "delete": "cut", "mute": "mute"}
_VERB_AND_REST = re.compile(r"^(cut|remove|delete|mute)\s+(.+)$")


def _normalise(text: str) -> str:
    return " ".join(text.lower().strip().rstrip(".!?").split())


def _single_range(phrase: str) -> bool:
    spans = timeexpr.parse(phrase)
    return len(spans) == 1 and spans[0].kind == "range"


def route(text: str) -> ParseResult | None:
    """The Intent for a simple command, or None when the LLM should read it."""
    clean = _normalise(text)
    if clean in _SIMPLE:
        return ParseResult(intents=[Intent(op=_SIMPLE[clean])])  # type: ignore[arg-type]
    found = _VERB_AND_REST.match(clean)
    if found is None:
        return None
    verb, phrase = found.groups()
    if not _RANGE.match(phrase):
        return None
    try:
        if not _single_range(phrase):
            return None
    except timeexpr.TimeParseError:
        return None  # e.g. "cut 2:00-1:00": let the resolver report it with the full context
    intent = Intent(op=_VERBS[verb], target=TimeTarget(time_text=phrase))  # type: ignore[arg-type]
    return ParseResult(intents=[intent])
