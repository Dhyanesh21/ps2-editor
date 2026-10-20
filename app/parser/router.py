"""Rule fast path: the few commands that need no LLM.

`route` answers only when the WHOLE instruction is one of these simple shapes:
  undo | redo | render           (with an optional "that" / "it")
  cut|remove|delete A-B          (A and B are clock times: 0:30-0:40, from 1:00 to 1:30)
  mute A to B
  speaker N is the host|guest [and speaker M is the host|guest]   (N, M a digit 1-9)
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
    "auto caption": "auto_caption",
    "auto-caption": "auto_caption",
    "auto caption the video": "auto_caption",
    "auto-caption the video": "auto_caption",
    "auto caption the whole video": "auto_caption",
    "auto-caption the whole video": "auto_caption",
    "add captions to the whole video": "auto_caption",
    "add captions to the video": "auto_caption",
    "add subtitles": "auto_caption",
    "add subtitles to the video": "auto_caption",
    "caption the whole video": "auto_caption",
    "caption the video": "auto_caption",
    "caption everything": "auto_caption",
}

# Two clock times joined by a dash or a word, optionally led by from/between.
_RANGE = re.compile(
    rf"^(?:(?:from|between)\s+)?{timeexpr.CLOCK}\s*(?:-|to|and|until|till)\s*{timeexpr.CLOCK}$"
)
_VERBS = {"cut": "cut", "remove": "cut", "delete": "cut", "mute": "mute"}
_VERB_AND_REST = re.compile(r"^(cut|remove|delete|mute)\s+(.+)$")
_ROLE = re.compile(r"^speaker ([1-9]) is the (host|guest)$")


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
    roles = _roles(clean)
    if roles is not None:
        return roles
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


def _roles(clean: str) -> ParseResult | None:
    """'speaker 2 is the host and speaker 1 is the guest' -> one assign_role per speaker."""
    intents = []
    for part in clean.split(" and "):
        found = _ROLE.match(part.strip().rstrip(","))
        if found is None:
            return None
        number, role = found.groups()
        intents.append(Intent(op="assign_role", role_speaker=f"speaker_{number}", role=role))  # type: ignore[arg-type]
    return ParseResult(intents=intents) if len(intents) <= 5 else None
