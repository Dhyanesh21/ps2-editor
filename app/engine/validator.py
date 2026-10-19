"""Validation of the language engine (M4). Pure: no I/O, clock or randomness.

Two checkpoints, both raising LanguageError with a code from the README table:
  validate_intent  on what the user MEANT, before any resolving (is it an edit? a supported one?
                   is an absolute speed inside 0.25x-4x?)
  validate_ops     on what we are about to DO (does the final speed stay inside the limits? does
                   it leave any video? do two parts of one instruction fight over the same part?)

Codes that only the resolver can know (OUT_OF_RANGE, NOTHING_TO_TARGET, WORDS_NOT_IN_EDIT) are
raised there, because they need the timeline and the transcript while the target is being found.
"""

from collections.abc import Mapping, Sequence
from decimal import Decimal
from fractions import Fraction

from app.engine.models import (
    Intent,
    OpCut,
    Operation,
    OpMute,
    OpReorder,
    OpSpeed,
    Timeline,
    TranscriptView,
)
from app.engine.timemap import ms_to_frame

SPEED_MIN = Fraction(1, 4)  # CLAUDE.md: speed limits 0.25x-4x
SPEED_MAX = Fraction(4)
_NOT_DONE_YET = {"auto_caption", "remove_fillers", "remove_silences", "protect_pause"}


class LanguageError(Exception):
    """An instruction that cannot be carried out. `code` is listed in the README error table."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


# ---------------- on the Intent ----------------
def validate_intent(intent: Intent) -> None:
    if intent.op == "not_an_edit":
        why = f": {intent.reason}" if intent.reason else ""
        raise LanguageError("NOT_AN_EDIT", f"That is not an edit I can make{why}")
    if intent.op in _NOT_DONE_YET:
        raise LanguageError("UNSUPPORTED", f"'{intent.op}' is not supported yet")
    if intent.op == "speed" and intent.factor is not None:
        factor = Fraction(Decimal(str(intent.factor))).limit_denominator(1000)  # no float maths
        if factor <= 0:
            raise LanguageError("SPEED_OUT_OF_LIMITS", "A speed must be more than zero")
        # "3x faster" is relative: only the result (factor x the speed already there) is
        # checked, later, in validate_ops
        if intent.factor_mode != "relative":
            _check_speed(factor)


def _check_speed(speed: Fraction) -> None:
    if not SPEED_MIN <= speed <= SPEED_MAX:
        shown = f"{float(speed):g}x"
        raise LanguageError(
            "SPEED_OUT_OF_LIMITS", f"{shown} is outside the allowed 0.25x to 4x: pick a speed in it"
        )


# ---------------- on the Operations ----------------
Piece = tuple[int, int]


def validate_ops(
    ops: Sequence[Operation],
    *,
    timeline: Timeline,
    view: TranscriptView,
    siblings: Sequence[Operation] = (),
) -> None:
    """`siblings` are the operations of the other parts of the SAME instruction (their times
    all mean the same timeline, so they can be compared directly)."""
    for op in ops:
        if isinstance(op, OpSpeed):
            _check_speed(Fraction(op.num, op.den))
    words = {w.word_id: (w.start_ms, w.end_ms) for w in view.words}
    for op in ops:
        for other in siblings:
            if _conflict(op, other, words):
                raise LanguageError(
                    "CONFLICTS_WITH_EDIT",
                    "Two parts of this instruction change the same part of the video in "
                    "different ways: split them into two instructions",
                )
    if any(isinstance(op, OpCut) for op in ops) and _frames_left(timeline, [*ops, *siblings]) == 0:
        raise LanguageError(
            "WOULD_REMOVE_EVERYTHING", "That would cut the whole video: keep some of it"
        )


def _span(op: Operation, words: Mapping[str, Piece]) -> Piece | None:
    if isinstance(op, (OpCut, OpSpeed)):
        return op.src_ms
    anchor = (
        op.anchor if isinstance(op, OpMute) else op.block if isinstance(op, OpReorder) else None
    )
    if anchor is not None and anchor.first_word in words and anchor.last_word in words:
        return words[anchor.first_word][0], words[anchor.last_word][1]
    return None


def _conflict(a: Operation, b: Operation, words: Mapping[str, Piece]) -> bool:
    """Two edits clash if they overlap in original time and cannot both be true: a cut removes
    what the other changes (a cut inside a moved block too), or two speeds disagree. Cuts, and
    speed + mute, agree."""
    first, second = _span(a, words), _span(b, words)
    if first is None or second is None or not (first[0] < second[1] and second[0] < first[1]):
        return False
    if isinstance(a, OpCut) and isinstance(b, OpCut):
        return False
    if isinstance(a, OpCut) or isinstance(b, OpCut):
        return True
    if isinstance(a, OpSpeed) and isinstance(b, OpSpeed):
        return Fraction(a.num, a.den) != Fraction(b.num, b.den)
    return False


def _frames_left(timeline: Timeline, ops: Sequence[Operation]) -> int:
    """Frames of the ORIGINAL still playing after the cuts: the playing segments minus the cuts."""
    fps = Fraction(timeline.source.fps.num, timeline.source.fps.den)
    left: list[Piece] = [(s.src_in_ms, s.src_out_ms) for s in timeline.segments]
    for op in ops:
        if not isinstance(op, OpCut):
            continue
        cut_from, cut_to = op.src_ms
        kept: list[Piece] = []
        for start, end in left:
            if cut_to <= start or cut_from >= end:
                kept.append((start, end))
                continue
            if start < cut_from:
                kept.append((start, cut_from))
            if cut_to < end:
                kept.append((cut_to, end))
        left = kept
    return sum(ms_to_frame(end, fps) - ms_to_frame(start, fps) for start, end in left)
