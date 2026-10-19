"""Clarify (M4): questions instead of guesses. Pure: no I/O, clock or randomness.

When the resolver finds several places that fit ("pricing" is said three times), or a repeat
could cut twice by accident, we ask. The question is kept as a PendingQuestion with everything
needed to resolve the SAME instruction again from the start, so nothing is ever half applied.

Reading the user's answer, first match wins, cheapest first (the decider is the last resort):
  1. the option's label, as shown ("0:24 'the pricing for teams scales'")
  2. an ordinal: "the second one", "2nd", "2", "last"
  3. a time: "the one at 0:24" (the current time each option was labelled with)
  4. decider.pick_one, which may only answer with one of OUR option ids
Nothing matched: ask once more with the same options, then give up (ANSWER_NOT_UNDERSTOOD).
A yes/no question uses the label ("yes"/"no") and then decider.yes_no.
"""

import re
from collections.abc import Callable, Sequence
from typing import Protocol

from app.engine.history import History, enabled_groups
from app.engine.models import (
    Clarification,
    OpCut,
    Operation,
    OpSpeed,
    Option,
    ParseResult,
    PendingQuestion,
    Span,
)
from app.engine.resolver import format_time, seconds
from app.engine.validator import LanguageError

YES, NO = "yes", "no"
_FILLER = {"the", "one", "option", "number", "choice", "answer", "please"}
_ORDINALS = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "last": -1}
_NUMBER = re.compile(r"^(\d+)(?:st|nd|rd|th)?$")
_CLOCK = re.compile(r"^\d+:\d{2}(?::\d{2})?")


class AnswerDecider(Protocol):
    """What the engine needs from app.decider.Decider (the engine may not import that package)."""

    def yes_no(self, question: str, text: str) -> bool | None: ...

    def pick_one(self, text: str, options: Sequence[Option]) -> str | None: ...


def _norm(text: str) -> str:
    return " ".join(text.lower().split()).rstrip(".!?")


# ---------------- the pending question ----------------
def start_question(
    clarification: Clarification,
    *,
    instruction: str,
    parse: ParseResult,
    choices: dict[int, str],
    timeline_hash: str,
) -> PendingQuestion:
    ids = {option.option_id for option in clarification.options}
    return PendingQuestion(
        question=clarification.question,
        options=clarification.options,
        instruction=instruction,
        parse=parse,
        choices=dict(choices),
        part_index=clarification.part_index,
        asked=1,
        timeline_hash=timeline_hash,
        kind="yes_no" if ids == {YES, NO} else "pick_one",
    )


def is_stale(pending: PendingQuestion, timeline_hash: str) -> bool:
    """The timeline moved on (an edit, an undo) since we asked, so the options may be wrong."""
    return pending.timeline_hash != timeline_hash


def with_choice(pending: PendingQuestion, option_id: str) -> dict[int, str]:
    """The answers so far plus this one, for the part the question was about."""
    return {**pending.choices, pending.part_index: option_id}


def reask(pending: PendingQuestion) -> PendingQuestion:
    """The answer was not understood. Ask again once with the same options, then give up."""
    if pending.asked >= 2:
        raise LanguageError(
            "ANSWER_NOT_UNDERSTOOD",
            "I still could not tell which one you mean: say the instruction again",
        )
    return pending.model_copy(update={"asked": pending.asked + 1})


# ---------------- reading the answer ----------------
def match_answer(
    text: str,
    pending: PendingQuestion,
    decider: AnswerDecider,
    parse_time: Callable[[str], list[Span]],
) -> str | None:
    """The option_id the user chose, or None when we cannot tell."""
    clean = _norm(text)
    if not clean:
        return None
    for option in pending.options:
        if _norm(option.label) == clean:
            return option.option_id
    if pending.kind == "yes_no":
        said = decider.yes_no(pending.question, text)
        return None if said is None else (YES if said else NO)

    number = _ordinal(clean)
    if number is not None:  # an ordinal that points past the options is a miss, not a guess
        index = len(pending.options) - 1 if number == -1 else number - 1
        return pending.options[index].option_id if 0 <= index < len(pending.options) else None
    by_time = _by_time(text, pending.options, parse_time)
    if by_time is not None:
        return by_time
    picked = decider.pick_one(text, pending.options)
    return picked if picked in {o.option_id for o in pending.options} else None


def _ordinal(clean: str) -> int | None:
    """'the second one' -> 2, 'last' -> -1, '3rd' -> 3. Anything with more words is not an ordinal."""
    words = [w for w in clean.split() if w not in _FILLER]
    if len(words) != 1:
        return None
    if words[0] in _ORDINALS:
        return _ORDINALS[words[0]]
    found = _NUMBER.match(words[0])
    return int(found.group(1)) if found else None


def _by_time(
    text: str, options: Sequence[Option], parse_time: Callable[[str], list[Span]]
) -> str | None:
    """'the one at 0:24': options are labelled with the current time of the hit ('0:24 ...')."""
    try:
        spans = parse_time(text)
    except ValueError:
        return None
    if len(spans) != 1 or spans[0].anchor != "start":
        return None
    clock = format_time(spans[0].start_ms)
    hits = [o for o in options if (m := _CLOCK.match(o.label)) and m.group(0) == clock]
    return hits[0].option_id if len(hits) == 1 else None


# ---------------- repeat protection ----------------
def check_repeat(
    instruction: str, history: History, ops: Sequence[Operation]
) -> Clarification | None:
    """Stop "Remove 0:30-0:40" sent twice from silently cutting twice.

    The user's times are CURRENT time, so after the first cut the same words point at different
    content. Same words as the last edit and a different place in the original: ask. The same
    place in the original: nothing would change, so say so.
    """
    groups = enabled_groups(history)
    if not groups or _norm(groups[-1].instruction) != _norm(instruction):
        return None
    last = groups[-1]
    if _bodies(last.ops) == _bodies(ops):
        raise LanguageError(
            "CONFLICTS_WITH_EDIT",
            f"'{last.instruction}' was already done to this exact part of the original: "
            "doing it again would change nothing",
        )
    where = _original_range(ops)
    if where and all(isinstance(op, OpCut) for op in ops):  # A3a: say what a second cut takes
        taken = sum(op.src_ms[1] - op.src_ms[0] for op in ops if isinstance(op, OpCut))
        return Clarification(
            question=f"You just cut '{last.instruction}' (current time). Sending it again would "
            f"cut the next {seconds(taken)} s too (original {where}). Cut it too?",
            options=[Option(option_id=YES, label="Yes"), Option(option_id=NO, label="No")],
            part_index=0,
        )
    effect = (
        f" (current time). Doing it again would act on what is there now (original {where})"
        if where
        else ""
    )
    return Clarification(
        question=f"You already asked '{last.instruction}'{effect}. Do it again?",
        options=[Option(option_id=YES, label="Yes"), Option(option_id=NO, label="No")],
        part_index=0,
    )


def _bodies(ops: Sequence[Operation]) -> list[dict[str, object]]:
    """The operations without their `why`: two edits are the same if they do the same thing."""
    return [op.model_dump(exclude={"why"}) for op in ops]


def _original_range(ops: Sequence[Operation]) -> str | None:
    pieces = [op.src_ms for op in ops if isinstance(op, (OpCut, OpSpeed))]
    if not pieces:
        return None
    return f"{format_time(min(p[0] for p in pieces))}-{format_time(max(p[1] for p in pieces))}"
