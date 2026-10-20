"""Resolver (M4): one Intent + the current Timeline + the Transcript -> Operations.

This is where words like "the first 30 seconds" or "the part about pricing" become exact
millisecond ranges and word ids. The LLM never gets here: it only produced the Intent.

Three possible results for one Intent:
  * a list of Operations, each with a `why` (Provenance)
  * a Clarification, when several places fit and the user must pick one
  * a LanguageError, with a code from the README table

How the hard parts work
-----------------------
Current time -> original time. The user's "0:15 to 0:25" is time in the EDITED video. Each
Segment of the timeline plays one piece of the original at one speed, so we walk the segments,
keep the part of the range that overlaps each one, and convert that part back through the
segment's speed (timemap.output_to_source). A range over three segments gives three pieces.
Pieces that touch in the original share the exact same millisecond, so no gap or overlap appears.

Frame snapping. Replay rounds every ms edge to a frame, half up. If the resolver already stores
ms that sit on a frame boundary (snap_ms), replay's rounding agrees with it, so a cut never
leaves a sub-frame sliver. A piece shorter than one frame is dropped; if nothing is left the
answer is NOTHING_TO_TARGET.

Speeds are exact fractions: the factor goes through Decimal(str(x)), never float arithmetic.

Pure: no I/O, clock or randomness. The time-phrase parser is passed in (`parse_time`) because the
engine may not import app.parser.
"""

import hashlib
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from typing import Literal

from app.engine.history import History, enabled_groups
from app.engine.models import (
    Anchor,
    CaptionRef,
    Clarification,
    EditGroup,
    EditRef,
    GroupType,
    Intent,
    MusicRef,
    OpCaption,
    OpCut,
    Operation,
    OpMusic,
    OpMute,
    OpProtect,
    OpReorder,
    OpRole,
    OpSpeed,
    OpStyle,
    Option,
    Provenance,
    Role,
    Span,
    Style,
    Target,
    Timeline,
    TimelineCaption,
    TimeTarget,
    TopicTarget,
    TranscriptView,
    WholeVideo,
    WordsTarget,
    WordView,
)
from app.engine.timemap import (
    TimeMapError,
    frame_to_ms,
    ms_to_frame,
    output_to_source,
    segment_out_ms,
    source_to_output,
)
from app.engine.validator import SPEED_MAX, LanguageError

SCORE_THRESHOLD = 0.7  # decider.score at or above this counts as "about the topic"
# embed.score (MiniLM cosine) at or above this counts: on the fake transcript 'cost' scores 0.32
# for "price" and 0.41 for "pricing", the best unrelated sentence 0.12 and 0.21 (ADR-0011)
EMBED_THRESHOLD = 0.27
TOPIC_OPTIONS_MAX = 10  # a topic question never lists more sentences than this
QUIET_SNAP_MS = 150  # O1a: a time-cut edge inside a word moves to silence at most this far
_LABEL_CHARS = 60
# ADR-0016: an auto caption is at most two 42-character subtitle lines and 6 s of original time
AUTO_CAPTION_MAX_CHARS = 84
AUTO_CAPTION_MAX_MS = 6000
_SIZES = ("s", "m", "l", "xl")
_HANDLED = {
    "cut", "keep_only", "speed", "mute", "bleep", "reorder", "caption", "style_caption", "music",
    "remove_fillers", "remove_silences", "protect_pause", "assign_role", "auto_caption",
}  # fmt: skip
MUSIC_GAIN_DB = -18.0  # generated background music sits well under speech
MUSIC_DUCK_DB = -12.0  # and dips a further 12 dB while someone talks

Piece = tuple[int, int]  # [start, end) in ORIGINAL ms


# ---------------- small public helpers ----------------
def format_time(ms: int) -> str:
    """ms -> 'm:ss' (or 'h:mm:ss'), seconds cut off, never rounded up."""
    hours, rest = divmod(ms // 1000, 3600)
    minutes, seconds = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes}:{seconds:02d}"


def snap_ms(ms: int, fps: Fraction) -> int:
    """The ms of the frame boundary replay will pick for `ms`. Idempotent."""
    return frame_to_ms(ms_to_frame(ms, fps), fps)


# ---------------- context shared by the helpers ----------------
@dataclass(frozen=True)
class _Ctx:
    instruction: str
    part_index: int
    timeline: Timeline
    view: TranscriptView
    history: History
    parse_time: Callable[[str], list[Span]]
    choice: str | None
    scores: Mapping[str, float]
    scored_by: Literal["decider", "embed"]
    fps: Fraction
    position: dict[str, int]  # word id -> index in view.words
    sentence_of: list[int]  # word index -> sentence index, -1 when in none


@dataclass(frozen=True)
class _Region:
    """What an Intent's target points at, still in ORIGINAL ms and not yet snapped."""

    pieces: tuple[Piece, ...]
    matched: str
    policy: Literal["current_output", "original"] = "current_output"
    decided_by: str | None = None
    anchor: tuple[str, str] | None = None  # first and last word id, when the target is words
    moment: int | None = None  # a single original-time moment ("caption at 0:10")
    rest: tuple[Piece, ...] | None = None  # time targets: everything outside, for keep_only
    quiet: tuple[Piece, ...] = ()  # (moved to, asked) for each edge the quiet snap moved
    parts: tuple[tuple[str, str], ...] | None = None  # first/last word of each separate run


def _fail(code: str, message: str) -> LanguageError:
    return LanguageError(code, message)


def clip(text: str) -> str:
    return text if len(text) <= _LABEL_CHARS else text[: _LABEL_CHARS - 1] + "…"


def _token(text: str) -> str:
    return re.sub(r"[^a-z0-9']", "", text.lower())


def _tokens(text: str) -> list[str]:
    return [t for t in (_token(part) for part in text.split()) if t]


def _make_ctx(
    intent_args: tuple[str, int],
    timeline: Timeline,
    view: TranscriptView,
    history: History,
    parse_time: Callable[[str], list[Span]],
    choice: str | None,
    scores: Mapping[str, float] | None,
    scored_by: Literal["decider", "embed"] = "decider",
) -> _Ctx:
    position = {w.word_id: i for i, w in enumerate(view.words)}
    sentence_of = [-1] * len(view.words)
    for s_index, sentence in enumerate(view.sentences):
        first, last = position.get(sentence.first_word), position.get(sentence.last_word)
        if first is not None and last is not None:
            for i in range(first, last + 1):
                sentence_of[i] = s_index
    return _Ctx(
        instruction=intent_args[0],
        part_index=intent_args[1],
        timeline=timeline,
        view=view,
        history=history,
        parse_time=parse_time,
        choice=choice,
        scores=scores or {},
        scored_by=scored_by,
        fps=Fraction(timeline.source.fps.num, timeline.source.fps.den),
        position=position,
        sentence_of=sentence_of,
    )


# ---------------- current time <-> original time ----------------
def _out_to_src(ctx: _Ctx, out_ms: int) -> int:
    try:
        return output_to_source(out_ms, ctx.timeline)
    except TimeMapError:
        raise _fail("OUT_OF_RANGE", f"{format_time(out_ms)} is outside the video") from None


def _current_to_source(ctx: _Ctx, start: int, end: int) -> tuple[Piece, ...]:
    """Current-time [start, end) -> original-time pieces, one per segment it overlaps."""
    pieces: list[Piece] = []
    for seg in ctx.timeline.segments:
        seg_start = frame_to_ms(seg.out_in_frame, ctx.fps)
        seg_end = frame_to_ms(seg.out_out_frame, ctx.fps)
        low, high = max(start, seg_start), min(end, seg_end)
        if low >= high:
            continue
        first = _out_to_src(ctx, low)
        # the end of a segment is its own src_out_ms: asking the map for it would land in the
        # NEXT segment (a moment on an edge belongs to the segment that starts there)
        last = seg.src_out_ms if high == seg_end else _out_to_src(ctx, high)
        pieces.append((first, last))
    return tuple(pieces)


def _span_ms(span: Span, length: int, tolerance: int) -> Piece:
    if span.anchor == "end":  # "the last 10 seconds": start_ms holds the count
        if span.start_ms > length + tolerance:
            raise _fail("OUT_OF_RANGE", f"The video is only {format_time(length)} long")
        return max(0, length - span.start_ms), length
    end = length if span.end_ms == -1 else span.end_ms
    return span.start_ms, end


def _time_region(
    ctx: _Ctx, target: TimeTarget, *, want_range: bool, quiet: bool = False
) -> _Region:
    text = target.time_text
    try:
        spans = ctx.parse_time(text)
        if not spans and not want_range:
            # a bare "80 seconds" is a length, not a place; where a moment is wanted (a caption,
            # a pause) it can only mean "at 80 seconds", whether or not the model kept the "at"
            spans = ctx.parse_time(f"at {text}")
    except ValueError:
        raise _fail("NOTHING_TO_TARGET", f"I could not read a time in '{text}'") from None
    if not spans:
        raise _fail("NOTHING_TO_TARGET", f"I could not find a time in '{text}'")
    if len(spans) > 1:
        raise _fail("NOTHING_TO_TARGET", f"'{text}' has more than one time: say one at a time")
    span = spans[0]
    original = span.basis == "original"
    if not original:  # "in the original" may sit outside the time phrase itself
        try:
            original = any(s.basis == "original" for s in ctx.parse_time(ctx.instruction))
        except ValueError:
            original = False
    policy: Literal["current_output", "original"] = "original" if original else "current_output"
    length = ctx.timeline.source.duration_ms if original else ctx.timeline.duration.ms
    tolerance = frame_to_ms(1, ctx.fps) + 1  # the last frame may end a few ms short of "1:00"

    start, end = _span_ms(span, length, tolerance)
    if span.kind == "point":
        if start >= length:
            raise _fail(
                "OUT_OF_RANGE", f"{format_time(start)} is after the end ({format_time(length)})"
            )
        if want_range:
            raise _fail("NOTHING_TO_TARGET", f"'{text}' is one moment: give a start and an end")
        moment = start if original else _out_to_src(ctx, start)
        return _Region(pieces=(), matched=text, policy=policy, moment=moment)
    if start >= length or end > length + tolerance:
        raise _fail(
            "OUT_OF_RANGE", f"'{text}' is outside the video, which is {format_time(length)} long"
        )
    end = min(end, length)
    if end <= start:
        raise _fail("NOTHING_TO_TARGET", f"'{text}' is an empty range")
    if original:
        pieces: tuple[Piece, ...] = ((start, end),)
        outside = tuple(p for p in ((0, start), (end, length)) if p[0] < p[1])
    else:
        pieces = _current_to_source(ctx, start, end)
        before = _current_to_source(ctx, 0, start) if start > 0 else ()
        after = _current_to_source(ctx, end, length) if end < length else ()
        outside = before + after
    region = _Region(pieces=pieces, matched=text, policy=policy, rest=outside)
    return _quiet_snap(ctx, region) if quiet else region


# ---------------- O1a: cut edges move to the nearest silence ----------------
def _quiet_point(ctx: _Ctx, ms: int) -> int | None:
    """Where an edge that falls INSIDE a word moves: the nearest silence, if it is at most
    QUIET_SNAP_MS away; None when the edge is not inside a word or no silence is that close.

    Silence is a gap between two words, or before the first / after the last word. Words that
    touch (one ends where the next starts) have no silence between them, so the run of touching
    words is crossed as one block: its start and its end are the only two candidates. A tie goes
    to the earlier one, so the answer never depends on anything but the words."""
    words = ctx.view.words
    inside = next((i for i, w in enumerate(words) if w.start_ms < ms < w.end_ms), None)
    if inside is None:
        return None
    first = last = inside
    while first > 0 and words[first - 1].end_ms >= words[first].start_ms:
        first -= 1
    while last + 1 < len(words) and words[last + 1].start_ms <= words[last].end_ms:
        last += 1
    distance, point = min(
        (ms - words[first].start_ms, words[first].start_ms),
        (words[last].end_ms - ms, words[last].end_ms),
    )
    return point if distance <= QUIET_SNAP_MS else None


def _quiet_snap(ctx: _Ctx, region: _Region) -> _Region:
    """Move the two OUTER edges of a time cut (original ms) out of the words they split.

    An edge only moves inside the segment that plays it: never into a part already cut or onto
    another speed. Edges where pieces meet (a range over several segments) are segment edges,
    not words, and stay. `rest` (what keep_only cuts) moves with them, so it still meets the
    region exactly. The frame snap runs after this, in _cut_ops."""
    if not region.pieces:
        return region
    pieces = list(region.pieces)
    rest = list(region.rest or ())
    moved: list[Piece] = []
    start, end = pieces[0][0], pieces[-1][1]
    new_start = _quiet_point(ctx, start)
    seg = next((g for g in ctx.timeline.segments if g.src_in_ms <= start < g.src_out_ms), None)
    if new_start is not None and seg is not None and seg.src_in_ms <= new_start < pieces[0][1]:
        pieces[0] = (new_start, pieces[0][1])
        rest = [(a, new_start if b == start else b) for a, b in rest]
        moved.append((new_start, start))
    new_end = _quiet_point(ctx, end)
    seg = next((g for g in ctx.timeline.segments if g.src_in_ms < end <= g.src_out_ms), None)
    if new_end is not None and seg is not None and pieces[-1][0] < new_end <= seg.src_out_ms:
        pieces[-1] = (pieces[-1][0], new_end)
        rest = [(new_end if a == end else a, b) for a, b in rest]
        moved.append((new_end, end))
    if not moved:
        return region
    return replace(
        region,
        pieces=tuple(pieces),
        rest=tuple(p for p in rest if p[0] < p[1]) if region.rest is not None else None,
        quiet=tuple(moved),
        decided_by="rule:quiet_snap",
    )


# ---------------- frames ----------------
def _snap_pieces(pieces: Sequence[Piece], fps: Fraction) -> tuple[list[Piece], int]:
    """Snap both edges of each piece to frame boundaries. Returns the kept pieces and the
    largest move in ms. A piece whose edges land on the same frame is shorter than a frame."""
    kept: list[Piece] = []
    shift = 0
    for first, last in pieces:
        if ms_to_frame(first, fps) == ms_to_frame(last, fps):
            continue
        snapped = (snap_ms(first, fps), snap_ms(last, fps))
        kept.append(snapped)
        shift = max(shift, abs(snapped[0] - first), abs(snapped[1] - last))
    return kept, shift


def _why(ctx: _Ctx, region: _Region, shift: int = 0) -> Provenance:
    return Provenance(
        instruction=ctx.instruction,
        matched=region.matched,
        time_policy=region.policy,
        decided_by=region.decided_by,
        snapped_ms=shift or None,
    )


# ---------------- choosing between several matches ----------------
def _pick[T](
    ctx: _Ctx, candidates: Sequence[tuple[str, str, T]], question: str
) -> T | Clarification:
    """One candidate: it. A choice made earlier: that one. Otherwise ask."""
    if ctx.choice is not None:
        for option_id, _, item in candidates:
            if option_id == ctx.choice:
                return item
        raise _fail("NOTHING_TO_TARGET", "That choice is not one of the options any more")
    if len(candidates) == 1:
        return candidates[0][2]
    return Clarification(
        question=question,
        options=[Option(option_id=oid, label=label) for oid, label, _ in candidates],
        part_index=ctx.part_index,
    )


def _answered(ctx: _Ctx, region: _Region) -> _Region:
    if ctx.choice is None:
        return region
    return replace(region, decided_by=f"answer={ctx.choice}")


# ---------------- words and topics ----------------
def _alive_at(ctx: _Ctx, first: int, last: int) -> int | None:
    """Output ms of the first word in words[first..last] that still plays, else None."""
    for word in ctx.view.words[first : last + 1]:
        played = source_to_output(word.start_ms, ctx.timeline)
        if played:
            return played[0]
    return None


def _find_hits(view: TranscriptView, tokens: list[str]) -> list[Piece]:
    """Word index ranges (first, last) where the tokens appear in a row. Punctuation and case
    are ignored; a word that is only punctuation is skipped."""
    indexed = [(i, _token(w.text)) for i, w in enumerate(view.words)]
    indexed = [(i, t) for i, t in indexed if t]
    hits: list[Piece] = []
    for start in range(len(indexed) - len(tokens) + 1):
        window = indexed[start : start + len(tokens)]
        if [t for _, t in window] == tokens:
            hits.append((window[0][0], window[-1][0]))
    return hits


def _words_region(ctx: _Ctx, target: WordsTarget) -> _Region | Clarification:
    tokens = _tokens(target.quote)
    if not tokens:
        raise _fail("NOTHING_TO_TARGET", "There were no words to look for")
    hits = _find_hits(ctx.view, tokens)
    if not hits:
        raise _fail("NOTHING_TO_TARGET", f"I could not find '{target.quote}' in what is said")
    alive = [(h, _alive_at(ctx, *h)) for h in hits]
    alive = [(h, t) for h, t in alive if t is not None]
    if not alive:
        raise _fail("WORDS_NOT_IN_EDIT", f"'{target.quote}' was only said in parts already cut")
    candidates: list[tuple[str, str, _Region]] = []
    for (first, last), played in alive:
        words = ctx.view.words[first : last + 1]
        sentence = ctx.sentence_of[first]
        shown = (
            ctx.view.sentences[sentence].text if sentence >= 0 else " ".join(w.text for w in words)
        )
        region = _Region(
            pieces=((words[0].start_ms, words[-1].end_ms),),
            matched=" ".join(w.text for w in words),
            anchor=(words[0].word_id, words[-1].word_id),
        )
        option_id = f"o_{words[0].word_id}_{words[-1].word_id}"
        candidates.append((option_id, f"{format_time(played or 0)} '{clip(shown)}'", region))
    question = f"'{target.quote}' is said {len(candidates)} times. Which one do you mean?"
    picked = _pick(ctx, candidates, question)
    if isinstance(picked, Clarification):
        return picked
    if target.extent is not None:
        picked = _extent_region(ctx, picked, target.extent)
    return _answered(ctx, picked)


def _extent_region(ctx: _Ctx, said: _Region, extent: Literal["after", "before"]) -> _Region:
    """'everything after I say thanks': from the end of those words to the end of the CURRENT
    video ('before': from the start to where they begin). The words themselves stay."""
    assert said.anchor is not None
    first = ctx.view.words[ctx.position[said.anchor[0]]]
    last = ctx.view.words[ctx.position[said.anchor[1]]]
    length = ctx.timeline.duration.ms
    if extent == "after":
        # where the last word stops playing: the segment holding its end, edge included
        out = next(
            segment_out_ms(seg, last.end_ms, ctx.fps)
            for seg in ctx.timeline.segments
            if seg.src_in_ms < last.end_ms <= seg.src_out_ms
        )
        span, rest = (out, length), (0, out)
        at = source_to_output(first.start_ms, ctx.timeline)[0]
    else:
        out = source_to_output(first.start_ms, ctx.timeline)[0]
        span, rest, at = (0, out), (out, length), out
    pieces = _current_to_source(ctx, *span) if span[0] < span[1] else ()
    if not pieces:
        raise _fail("NOTHING_TO_TARGET", f"Nothing plays {extent} '{said.matched}'")
    return _Region(
        pieces=pieces,
        matched=f"everything {extent} '{said.matched}' at {format_time(at)}",
        rest=_current_to_source(ctx, *rest) if rest[0] < rest[1] else (),
    )


def _sentence_candidate(
    ctx: _Ctx, index: int, played: int, decided_by: str | None = None
) -> tuple[str, str, _Region]:
    sentence = ctx.view.sentences[index]
    region = _Region(
        pieces=((sentence.start_ms, sentence.end_ms),),
        matched=sentence.text,
        decided_by=decided_by,
        anchor=(sentence.first_word, sentence.last_word),
    )
    option_id = f"o_{sentence.first_word}_{sentence.last_word}"
    return option_id, f"{format_time(played)} '{clip(sentence.text)}'", region


def _topic_order(
    lexical: Sequence[int], scored: Mapping[int, float], scored_by: Literal["decider", "embed"]
) -> list[int]:
    """Which sentences a topic question lists, in the order the user sees them (A2c).

    `lexical`: indexes of sentences that say the topic word, in transcript order, all alive.
    `scored`: other alive sentences -> their score. A decider score is an LLM's 0..1 guess
    (SCORE_THRESHOLD applies); an embed score is a MiniLM cosine (needs its own floor).
    Return at most TOPIC_OPTIONS_MAX indexes; "the second one" means the second in this list.
    """
    floor = SCORE_THRESHOLD if scored_by == "decider" else EMBED_THRESHOLD
    meaning = [i for i in scored if scored[i] >= floor]
    # over the cap, word hits are kept first (earliest first), then the best meaning hits
    meaning.sort(key=lambda i: (-scored[i], i))
    kept = [*lexical, *meaning][:TOPIC_OPTIONS_MAX]
    # shown in transcript order: options are labelled by time, so "the second one" is the
    # second in the video, whichever way it was found
    return sorted(kept)


def speaker_roles(history: History) -> dict[str, str]:
    """role -> speaker id, from the switched-on role groups, oldest first: a later one wins, and
    a speaker given a new role loses the old one ('speaker 2 is the host' after 'speaker 2 is
    the guest' leaves no guest)."""
    roles: dict[str, str] = {}
    for group in enabled_groups(history):
        for op in group.ops:
            if isinstance(op, OpRole):
                roles = {r: who for r, who in roles.items() if who != op.speaker}
                roles[op.role] = op.speaker
    return roles


def _speakers(view: TranscriptView) -> list[str]:
    return sorted({w.speaker for w in view.words if w.speaker})


def _no_such_speaker(view: TranscriptView, speaker: str) -> LanguageError:
    present = ", ".join(_speakers(view)) or "none"
    return _fail("NOTHING_TO_TARGET", f"There is no {speaker} in this video (speakers: {present})")


def _role_ops(ctx: _Ctx, intent: Intent) -> list[Operation]:
    """'speaker 2 is the host': stored as an edit, read back by speaker_roles."""
    if intent.role_speaker is None or intent.role is None:
        raise _fail("UNSUPPORTED", "Say who is who, for example 'speaker 1 is the host'")
    if intent.role_speaker not in _speakers(ctx.view):
        raise _no_such_speaker(ctx.view, intent.role_speaker)
    why = Provenance(instruction=ctx.instruction, matched=f"{intent.role_speaker} = {intent.role}")
    return [OpRole(speaker=intent.role_speaker, role=intent.role, why=why)]


def _who(ctx: _Ctx, speaker: str | None) -> tuple[str | None, Role | None]:
    """The target's speaker as (speaker id, its role): 'the guest' is looked up in the roles
    given so far; 'speaker_2' is taken as said, with the role it holds, if any."""
    if speaker is None:
        return None, None
    roles = speaker_roles(ctx.history)
    if speaker in ("host", "guest"):
        found = roles.get(speaker)
        if found is None:
            raise _fail(
                "UNSUPPORTED",
                f"I do not know who the {speaker} is yet: say 'speaker 1 is the {speaker}' "
                "first, or use a time or a quote",
            )
        return found, "host" if speaker == "host" else "guest"
    if speaker not in _speakers(ctx.view):
        raise _no_such_speaker(ctx.view, speaker)
    held = next((r for r, who in roles.items() if who == speaker), None)
    return speaker, "host" if held == "host" else "guest" if held == "guest" else None


def _sentence_speaker(ctx: _Ctx, index: int) -> str | None:
    first = ctx.position.get(ctx.view.sentences[index].first_word)
    return None if first is None else ctx.view.words[first].speaker


def _topic_region(ctx: _Ctx, target: TopicTarget, op: str) -> _Region | Clarification:
    tokens = _tokens(target.query)
    if not tokens:
        raise _fail("NOTHING_TO_TARGET", "There was no topic to look for")
    speaker, role = _who(ctx, target.speaker)

    def speaker_ok(index: int) -> bool:
        return speaker is None or _sentence_speaker(ctx, index) == speaker

    said = sorted({ctx.sentence_of[first] for first, _ in _find_hits(ctx.view, tokens)} - {-1})
    lexical = [i for i in said if speaker_ok(i)]
    scored: dict[int, float] = {}
    for index, sentence in enumerate(ctx.view.sentences):
        score = ctx.scores.get(sentence.sentence_id)
        if score is not None and index not in lexical and speaker_ok(index):
            scored[index] = score

    def alive(index: int) -> int | None:
        sentence = ctx.view.sentences[index]
        return _alive_at(ctx, ctx.position[sentence.first_word], ctx.position[sentence.last_word])

    # only sentences still in the edit compete for the slots in the question
    lexical_alive = [i for i in lexical if alive(i) is not None]
    scored_alive = {i: v for i, v in scored.items() if alive(i) is not None}
    candidates: list[tuple[str, str, _Region]] = []
    for index in _topic_order(lexical_alive, scored_alive, ctx.scored_by):
        played = alive(index)
        assert played is not None
        decided_by = None
        if index in scored_alive:
            decided_by = f"{ctx.scored_by}.score={scored_alive[index]:g}"
        candidates.append(_sentence_candidate(ctx, index, played, decided_by))
    if not candidates:
        if lexical:
            raise _fail("WORDS_NOT_IN_EDIT", f"'{target.query}' was only said in parts already cut")
        raise _fail("NOTHING_TO_TARGET", f"I could not find a part about '{target.query}'")
    if target.scope == "all" or (role is not None and len(candidates) == 1):
        floor = SCORE_THRESHOLD if ctx.scored_by == "decider" else EMBED_THRESHOLD
        found = {i: "word" for i in lexical_alive}
        found |= {i: f"{ctx.scored_by}.score={v:g}" for i, v in scored_alive.items() if v >= floor}
        topical = set(said) | {
            i
            for i, s in enumerate(ctx.view.sentences)
            if ctx.scores.get(s.sentence_id, 0.0) >= floor
        }
        lines = _Lines(target.query, speaker, role, found, topical)
        return _all_region(ctx, lines, lead_ins=op == "cut")
    question = f"I found {len(candidates)} parts about '{target.query}'. Which one do you mean?"
    picked = _pick(ctx, candidates, question)
    return picked if isinstance(picked, Clarification) else _answered(ctx, picked)


@dataclass(frozen=True)
class _Lines:
    """What 'everything <speaker> says about <topic>' found, before it becomes a region."""

    query: str
    speaker: str | None
    role: Role | None
    found: Mapping[int, str]  # sentence index -> how it was found ("word", "embed.score=0.4")
    topical: set[int]  # every sentence about the topic, ANY speaker (for the lead-in)


_OTHER: dict[Role, Role] = {"host": "guest", "guest": "host"}
LEAD_IN = "o_with_lead_in"


def _runs(indexes: Sequence[int]) -> list[list[int]]:
    """Sentence indexes in a row (nothing said between them) grouped together."""
    runs: list[list[int]] = []
    for index in sorted(indexes):
        if runs and runs[-1][-1] + 1 == index:
            runs[-1].append(index)
        else:
            runs.append([index])
    return runs


def _lead_ins(ctx: _Ctx, lines: _Lines) -> list[list[int]]:
    """For each run of the speaker's matched sentences: the other role's turn just before it,
    when that turn ASKS about the topic: from its last sentence about the topic that comes at or
    before its last question, to the end of the turn. A turn about the topic that asks nothing
    (on AMI, the host's own dog story) or a question off the topic ("Do you?") is no lead-in.

    'The turn just before' skips back over the speaker's own unmatched sentences first ("Okay.
    So, this one here."), so a reply that starts with small talk still finds its question."""
    if lines.role is None or lines.speaker is None:
        return []
    other = speaker_roles(ctx.history).get(_OTHER[lines.role])
    if other is None:
        return []
    found: list[list[int]] = []
    for run in _runs(list(lines.found)):
        end = run[0] - 1
        while end >= 0 and _sentence_speaker(ctx, end) == lines.speaker:
            end -= 1
        if end < 0 or _sentence_speaker(ctx, end) != other:
            continue
        start = end
        while start > 0 and _sentence_speaker(ctx, start - 1) == other:
            start -= 1
        turn = range(start, end + 1)
        asks = [i for i in turn if ctx.view.sentences[i].text.rstrip().endswith("?")]
        about = [i for i in turn if i in lines.topical and asks and i <= asks[-1]]
        if not about:
            continue
        first = about[-1]
        if any(_alive_at_sentence(ctx, i) is None for i in range(first, end + 1)):
            continue
        lead_in = list(range(first, end + 1))
        if lead_in not in found:
            found.append(lead_in)
    return found


def _alive_at_sentence(ctx: _Ctx, index: int) -> int | None:
    sentence = ctx.view.sentences[index]
    return _alive_at(ctx, ctx.position[sentence.first_word], ctx.position[sentence.last_word])


def _all_region(ctx: _Ctx, lines: _Lines, *, lead_ins: bool) -> _Region | Clarification:
    """Every matched sentence as one region, one piece per run. When the other role asked
    about it just before, the user decides whether that lead-in goes too: never guessed."""
    asked = _lead_ins(ctx, lines) if lead_ins else []
    whose = f"the {lines.role}'s ({lines.speaker})" if lines.role else lines.speaker
    only = f"o_{lines.role}_only"
    other = _OTHER[lines.role] if lines.role else None
    with_lead_in = False
    if asked:
        if ctx.choice is None:
            first = ctx.view.sentences[asked[0][0]]
            at = format_time(_alive_at_sentence(ctx, asked[0][0]) or 0)
            count = f"{len(asked)} lead-ins, the first" if len(asked) > 1 else "lead-in"
            return Clarification(
                question=f"The {other} asks about it just before. Cut only {whose} lines, or "
                f"the {other}'s lead-in too?",
                options=[
                    Option(option_id=only, label=f"Only the {lines.role}'s lines"),
                    Option(
                        option_id=LEAD_IN,
                        label=f"Also the {other}'s {count} '{clip(first.text)}' at {at}",
                    ),
                ],
                part_index=ctx.part_index,
            )
        if ctx.choice not in (only, LEAD_IN):
            raise _fail("NOTHING_TO_TARGET", "That choice is not one of the options any more")
        with_lead_in = ctx.choice == LEAD_IN
    chosen = sorted(lines.found)
    taken = sorted({*chosen, *(i for run in asked for i in run)}) if with_lead_in else chosen
    sentences = ctx.view.sentences
    runs = _runs(taken)
    count = f"{len(chosen)} of {whose} sentences" if whose else f"{len(chosen)} sentences"
    matched = f"{count} about '{lines.query}'"
    if with_lead_in:
        matched += f" and the {other}'s lead-in"
    how = [f"{sentences[i].sentence_id}={lines.found[i]}" for i in chosen]
    if with_lead_in:
        how += [f"lead_in={sentences[i].sentence_id}" for run in asked for i in run]
    head = (
        f"speaker:{lines.role}={lines.speaker}"
        if lines.role
        else (f"speaker:{lines.speaker}" if lines.speaker else "topic:all")
    )
    if ctx.choice is not None and asked:
        how.append(f"answer={ctx.choice}")
    return _Region(
        pieces=tuple((sentences[r[0]].start_ms, sentences[r[-1]].end_ms) for r in runs),
        matched=matched,
        decided_by="; ".join([head, *how]),
        parts=tuple((sentences[r[0]].first_word, sentences[r[-1]].last_word) for r in runs),
    )


def _caption_candidates(ctx: _Ctx) -> list[tuple[str, str, TimelineCaption]]:
    """Every caption a user can still see, as options labelled '<text>' at <current time>."""
    candidates: list[tuple[str, str, TimelineCaption]] = []
    for cap in sorted(ctx.timeline.captions, key=lambda c: c.caption_id):
        where = ""
        if cap.out_in_frame is not None:
            where = f" at {format_time(frame_to_ms(cap.out_in_frame, ctx.fps))}"
        candidates.append((f"o_{cap.caption_id}", f"'{clip(cap.text)}'{where}", cap))
    return candidates


def _caption_region(ctx: _Ctx) -> _Region | Clarification:
    """'cut that caption': the words the caption sits on. A hidden caption cannot be meant."""
    shown = [c for c in _caption_candidates(ctx) if c[2].status != "hidden"]
    if not shown:
        raise _fail("NOTHING_TO_TARGET", "There is no caption on screen to point at")
    picked = _pick(ctx, shown, "Which caption do you mean?")
    if isinstance(picked, Clarification):
        return picked
    first, last = picked.anchor.first_word, picked.anchor.last_word
    region = _Region(
        pieces=(
            (
                ctx.view.words[ctx.position[first]].start_ms,
                ctx.view.words[ctx.position[last]].end_ms,
            ),
        ),
        matched=f"caption {picked.caption_id} '{picked.text}'",
        anchor=(first, last),
    )
    return _answered(ctx, region)


def _whole_region(ctx: _Ctx) -> _Region:
    words = ctx.view.words
    return _Region(
        pieces=_current_to_source(ctx, 0, ctx.timeline.duration.ms),
        matched="the whole video",
        anchor=(words[0].word_id, words[-1].word_id) if words else None,
        rest=(),
    )


def _region(
    ctx: _Ctx, target: Target | None, op: str, *, want_range: bool
) -> _Region | Clarification:
    if isinstance(target, TimeTarget):
        return _time_region(ctx, target, want_range=want_range, quiet=op in ("cut", "keep_only"))
    if isinstance(target, WordsTarget):
        return _words_region(ctx, target)
    if isinstance(target, TopicTarget):
        return _topic_region(ctx, target, op)
    if isinstance(target, WholeVideo):
        return _whole_region(ctx)
    if isinstance(target, CaptionRef):
        return _caption_region(ctx)
    if target is None or target.kind == "vague":
        hint = getattr(target, "hint", None)
        said = f" ('{hint}')" if hint else ""
        raise _fail(
            "NOTHING_TO_TARGET", f"I cannot tell which part you mean{said}: give a time or a quote"
        )
    raise _fail("UNSUPPORTED", f"'{op}' cannot be applied to {target.kind.replace('_', ' ')}")


# ---------------- one builder per op ----------------
def _cut_ops(
    ctx: _Ctx, region: _Region, pieces: Sequence[Piece], empty_message: str
) -> list[Operation]:
    if region.parts:  # one speaker's lines: a frame edge never reaches into a word outside them
        kept, shift = _snap_lines(ctx, pieces)
    else:
        kept, shift = _snap_pieces(pieces, ctx.fps)
    if not kept:
        raise _fail("NOTHING_TO_TARGET", empty_message)
    # an edge the quiet snap moved: snapped_ms is how far it went in all, quiet point + frame
    shift = max([shift, *(abs(snap_ms(to, ctx.fps) - asked) for to, asked in region.quiet)])
    why = _why(ctx, region, shift)
    return [OpCut(src_ms=piece, why=why) for piece in kept]


def _snap_lines(ctx: _Ctx, pieces: Sequence[Piece]) -> tuple[list[Piece], int]:
    """_snap_pieces for one speaker's lines: an edge that rounds OUT into a word outside its
    piece takes the frame on the inner side instead (AMI 378.48 s would take 15 ms of the
    host's 'I'). A few ms of the speaker's own word is better than any of someone else's."""
    kept: list[Piece] = []
    shift = 0
    for first, last in pieces:
        start, end = snap_ms(first, ctx.fps), snap_ms(last, ctx.fps)
        if start < first and any(start < w.end_ms <= first for w in ctx.view.words):
            start = frame_to_ms(ms_to_frame(start, ctx.fps) + 1, ctx.fps)
        if end > last and any(last <= w.start_ms < end for w in ctx.view.words):
            end = frame_to_ms(ms_to_frame(end, ctx.fps) - 1, ctx.fps)
        if start >= end:
            continue  # shorter than a frame once kept off the neighbours
        kept.append((start, end))
        shift = max(shift, abs(start - first), abs(end - last))
    return kept, shift


def _complement(pieces: Sequence[Piece], length: int) -> tuple[Piece, ...]:
    """Everything in [0, length) that no piece covers (original ms)."""
    gaps: list[Piece] = []
    cursor = 0
    for first, last in sorted(pieces):
        if first > cursor:
            gaps.append((cursor, first))
        cursor = max(cursor, last)
    if cursor < length:
        gaps.append((cursor, length))
    return tuple(gaps)


def _keep_only_ops(ctx: _Ctx, region: _Region) -> list[Operation]:
    rest = region.rest
    if rest is None:  # words and topics: keep that span, cut everything around it
        rest = _complement(region.pieces, ctx.timeline.source.duration_ms)
    return _cut_ops(ctx, region, rest, "That is already the whole video: there is nothing to cut")


def _speed_factor(intent: Intent) -> tuple[Fraction, bool]:
    """(factor as an exact fraction, relative?). No float arithmetic."""
    if intent.factor is None:
        raise _fail("UNSUPPORTED", "Say how fast, for example '2x' or 'half speed'")
    factor = Fraction(Decimal(str(intent.factor))).limit_denominator(1000)
    if factor <= 0:
        raise _fail("SPEED_OUT_OF_LIMITS", "A speed must be more than zero")
    return factor, intent.factor_mode == "relative"


def _speed_ops(ctx: _Ctx, region: _Region, factor: Fraction, relative: bool) -> list[Operation]:
    ops: list[Operation] = []
    for first, last in region.pieces:
        for seg in ctx.timeline.segments:  # keep each piece to the segment that plays it
            low, high = max(first, seg.src_in_ms), min(last, seg.src_out_ms)
            if low >= high:
                continue
            kept, shift = _snap_pieces([(low, high)], ctx.fps)
            if not kept:
                continue
            speed = factor * Fraction(seg.speed.num, seg.speed.den) if relative else factor
            ops.append(
                OpSpeed(
                    src_ms=kept[0],
                    num=speed.numerator,
                    den=speed.denominator,
                    why=_why(ctx, region, shift),
                )
            )
    if not ops:
        raise _fail("NOTHING_TO_TARGET", "That part is already cut or shorter than one frame")
    return ops


# "make it faster" with no number: how much is asked, never guessed (7.5)
_FASTER = (
    ("o_faster_5_4", "1.25x faster", Fraction(5, 4)),
    ("o_faster_3_2", "1.5x faster", Fraction(3, 2)),
    ("o_faster_2", "2x faster", Fraction(2)),
)


def _shown_speed(speed: Fraction) -> str:
    return f"{float(speed):g}x"


def _faster_ops(ctx: _Ctx, intent: Intent) -> list[Operation] | Clarification:
    """Speed with factor_mode 'relative' and no factor: ask how much faster, then multiply.

    A time the user named is used as given. Otherwise ('it', the whole video, an earlier edit)
    the parts already playing at a speed other than 1x are meant, or the whole video when none
    are. A choice that would take any of those parts past 4x is left out of the question.
    """
    sped = [s for s in ctx.timeline.segments if (s.speed.num, s.speed.den) != (1, 1)]
    if isinstance(intent.target, TimeTarget):
        region = _time_region(ctx, intent.target, want_range=True)
        low, high = region.pieces[0][0], region.pieces[-1][1]
        playing = [s for s in ctx.timeline.segments if s.src_in_ms < high and s.src_out_ms > low]
        now = "That part plays at {speeds} now."
    elif intent.target is None or intent.target.kind in ("whole_video", "edit_ref", "vague"):
        if sped:
            pieces = tuple((s.src_in_ms, s.src_out_ms) for s in sped)
            region, playing = _Region(pieces=pieces, matched="the sped-up parts"), sped
            now = "The sped-up parts play at {speeds} now."
        else:
            region, playing = _whole_region(ctx), list(ctx.timeline.segments)
            now = "It all plays at {speeds} now."
    else:
        raise _fail("UNSUPPORTED", "Say how much faster, for example '1.5x faster'")
    speeds = list(dict.fromkeys(Fraction(s.speed.num, s.speed.den) for s in playing))
    fastest = max(speeds, default=Fraction(1))
    allowed = [(oid, label, f) for oid, label, f in _FASTER if f * fastest <= SPEED_MAX]
    if not allowed:
        raise _fail(
            "SPEED_OUT_OF_LIMITS", f"That already plays at {_shown_speed(fastest)}: 4x is the most"
        )
    if ctx.choice is None:
        shown = " and ".join(_shown_speed(x) for x in speeds)
        return Clarification(
            question="How much faster? " + now.format(speeds=shown),
            options=[Option(option_id=oid, label=label) for oid, label, _ in allowed],
            part_index=ctx.part_index,
        )
    for oid, _, factor in allowed:
        if oid == ctx.choice:
            return _speed_ops(ctx, region, factor, relative=True)
    raise _fail("NOTHING_TO_TARGET", "That choice is not one of the options any more")


def _overlapping_words(ctx: _Ctx, pieces: Sequence[Piece]) -> tuple[str, str] | None:
    hit = [
        w.word_id
        for w in ctx.view.words
        if any(w.start_ms < last and w.end_ms > first for first, last in pieces)
    ]
    return (hit[0], hit[-1]) if hit else None


def _anchor(ctx: _Ctx, region: _Region) -> tuple[str, str]:
    if region.anchor is not None:
        return region.anchor
    if region.moment is not None:  # the sentence it falls in, else the next one, else the last
        sentences = ctx.view.sentences
        inside = [s for s in sentences if s.start_ms <= region.moment <= s.end_ms]
        later = [s for s in sentences if s.start_ms > region.moment]
        chosen = (
            inside[0] if inside else later[0] if later else sentences[-1] if sentences else None
        )
        if chosen is not None:
            return chosen.first_word, chosen.last_word
    else:
        found = _overlapping_words(ctx, region.pieces)
        if found is not None:
            return found
    raise _fail("NOTHING_TO_TARGET", "There are no spoken words there")


def _mute_ops(ctx: _Ctx, region: _Region, kind: Literal["mute", "bleep"]) -> list[Operation]:
    """Mute and bleep share one path: both sit on the words, only the sound differs."""
    if region.parts:  # separate runs ('everything the guest says'): one effect each, so the
        # words said between them by someone else are never muted too
        return [
            OpMute(op=kind, anchor=Anchor(first_word=a, last_word=b), why=_why(ctx, region))
            for a, b in region.parts
        ]
    anchor = region.anchor or _overlapping_words(ctx, region.pieces)
    if anchor is None:
        raise _fail("NOTHING_TO_TARGET", f"There are no spoken words there to {kind}")
    return [
        OpMute(
            op=kind,
            anchor=Anchor(first_word=anchor[0], last_word=anchor[1]),
            why=_why(ctx, region),
        )
    ]


def _is_edge(target: Target, edge: set[str]) -> bool:
    """'the start' / 'the very end of the video': a time phrase with no number, only an edge."""
    if not isinstance(target, TimeTarget):
        return False
    words = set(_tokens(target.time_text)) - {"the", "very", "of", "video", "clip"}
    return bool(words) and words <= edge


def _after_word(ctx: _Ctx, target: Target | None, block: tuple[str, str]) -> tuple[str | None, str]:
    """Where a moved block goes: the word it will play after (None = the very start), and how to
    say that place in the `why`.

      nothing / 'the start'   None
      'the end'               the last word still playing that is not in the block
      a quote or a topic      the last word of that match
      a moment ('at 0:15')    the last word that ends at or before it (original ms)
      a range                 the last word inside it

    Only the block may ask a question: one instruction keeps one answer per part, so a place that
    matches several spots is refused with a hint to quote more words. A place inside the block
    itself is REORDER_INTO_SELF, said here in words instead of failing later in replay.
    """
    first, last = ctx.position[block[0]], ctx.position[block[1]]
    words = ctx.view.words
    if target is None or _is_edge(target, _BEGINNING):
        return None, "the start"
    index: int | None
    if _is_edge(target, {"end", "ending"}):
        playing = [
            i
            for i, word in enumerate(words)
            if not first <= i <= last and source_to_output(word.start_ms, ctx.timeline)
        ]
        index = playing[-1] if playing else None
    else:
        found = _region(replace(ctx, choice=None), target, "reorder", want_range=False)
        if isinstance(found, Clarification):
            raise _fail(
                "NOTHING_TO_TARGET",
                f"{found.question} Quote more words for where it should go",
            )
        if found.anchor is not None:
            index = ctx.position[found.anchor[1]]
        elif found.moment is not None:
            moment = found.moment
            before = [i for i, word in enumerate(words) if word.end_ms <= moment]
            if not before:
                return None, "the start"
            index = before[-1]
        else:
            hit = _overlapping_words(ctx, found.pieces)
            index = ctx.position[hit[1]] if hit else None
    if index is None:
        raise _fail("NOTHING_TO_TARGET", "There are no spoken words there to move it after")
    if first <= index <= last:
        raise _fail("REORDER_INTO_SELF", "It cannot go after a word inside the part being moved")
    return words[index].word_id, f"after '{words[index].text}'"


def _reorder_ops(ctx: _Ctx, intent: Intent, region: _Region) -> list[Operation]:
    block = region.anchor or _overlapping_words(ctx, region.pieces)
    if block is None:
        raise _fail("NOTHING_TO_TARGET", "There are no spoken words there to move")
    after, where = _after_word(ctx, intent.after, block)
    return [
        OpReorder(
            block=Anchor(first_word=block[0], last_word=block[1]),
            after_word=after,
            why=_why(ctx, replace(region, matched=f"{region.matched} -> {where}")),
        )
    ]


def generated_music_sha256(seed: int) -> str:
    """The asset id of generated music: the audio is made from the seed at render time, so the
    seed (and the generator version) is all that identifies it."""
    return hashlib.sha256(f"generated-music:v1:{seed}".encode()).hexdigest()


def _music_ops(ctx: _Ctx, intent: Intent, offset: int) -> list[Operation]:
    if intent.music_source == "uploaded":
        raise _fail("UNSUPPORTED", "Uploaded music is not supported yet: ask for background music")
    if intent.target is not None and not isinstance(intent.target, WholeVideo):
        raise _fail("UNSUPPORTED", "Music can only go under the whole video for now")
    used = sum(
        1 for group in ctx.history.groups for op in group.ops if isinstance(op, OpMusic)
    )  # switched-off groups count: like caption ids, a seed is never reused
    seed = used + offset + 1
    return [
        OpMusic(
            asset_sha256=generated_music_sha256(seed),
            generated_seed=seed,
            placement="whole_video",
            gain_db=MUSIC_GAIN_DB,
            duck_db=MUSIC_DUCK_DB,
            why=Provenance(instruction=ctx.instruction, matched="the whole video"),
        )
    ]


def _step_size(current: str | None, change: str | None) -> Literal["s", "m", "l", "xl"] | None:
    """'bigger' / 'smaller' become one real step from the current size (default m)."""
    if change not in ("bigger", "smaller"):
        return change  # type: ignore[return-value]  # already s/m/l/xl, or None
    index = _SIZES.index(current or "m")
    index = min(index + 1, len(_SIZES) - 1) if change == "bigger" else max(index - 1, 0)
    return _SIZES[index]  # type: ignore[return-value]


def _caption_ops(ctx: _Ctx, intent: Intent, region: _Region, offset: int) -> list[Operation]:
    first, last = _anchor(ctx, region)
    used = sum(
        1 for group in ctx.history.groups for op in group.ops if isinstance(op, OpCaption)
    )  # switched-off groups count: a caption id is never reused
    style = intent.style or Style()
    return [
        OpCaption(
            caption_id=f"cap_{used + offset + 1:04d}",
            anchor=Anchor(first_word=first, last_word=last),
            text=intent.text or "",
            style=Style(
                color=style.color, size=_step_size(None, style.size), position=style.position
            ),
            why=_why(ctx, region),
        )
    ]


def _auto_caption_ops(ctx: _Ctx, intent: Intent, offset: int) -> list[Operation]:
    """'Auto-caption the video' (ADR-0016): a caption on every chunk of every sentence, all in one
    group so one undo takes them back. Sentences already cut get one too: replay hides it until
    the cut is restored."""
    _whole_video_only(intent)
    for group in enabled_groups(ctx.history):
        if any(isinstance(op, OpCaption) and op.kind == "auto_caption" for op in group.ops):
            raise _fail(
                "ALREADY_AUTO_CAPTIONED",
                f"The video already has auto captions (from '{group.instruction}'): undo that "
                "edit first to make them again",
            )
    if not ctx.view.sentences:
        raise _fail("NOTHING_TO_TARGET", "There is no speech to caption")
    used = sum(
        1 for group in ctx.history.groups for op in group.ops if isinstance(op, OpCaption)
    )  # switched-off groups count: a caption id is never reused
    why = Provenance(
        instruction=ctx.instruction, matched="every sentence", decided_by="rule:auto_caption"
    )
    ops: list[Operation] = []
    for sentence in ctx.view.sentences:
        words = ctx.view.words[
            ctx.position[sentence.first_word] : ctx.position[sentence.last_word] + 1
        ]
        for first, last, text in _chunks(words):
            ops.append(
                OpCaption(
                    caption_id=f"cap_{used + offset + len(ops) + 1:04d}",
                    anchor=Anchor(first_word=first, last_word=last),
                    text=text,
                    style=Style(),
                    kind="auto_caption",
                    why=why,
                )
            )
    return ops


def _chunks(words: Sequence[WordView]) -> list[tuple[str, str, str]]:
    """One sentence as caption-sized runs of words: (first id, last id, text). A run grows while
    its text fits AUTO_CAPTION_MAX_CHARS and its first start to last end fits AUTO_CAPTION_MAX_MS;
    a word too long for the limit on its own is a run of its own."""
    runs: list[list[WordView]] = []
    for word in words:
        if runs:
            run = runs[-1]
            text = " ".join(w.text for w in (*run, word))
            if (
                len(text) <= AUTO_CAPTION_MAX_CHARS
                and word.end_ms - run[0].start_ms <= AUTO_CAPTION_MAX_MS
            ):
                run.append(word)
                continue
        runs.append([word])
    return [(run[0].word_id, run[-1].word_id, " ".join(w.text for w in run)) for run in runs]


def _style_caption_ops(ctx: _Ctx, intent: Intent) -> list[Operation] | Clarification:
    if intent.style is None:
        raise _fail("UNSUPPORTED", "Say what to change about the caption: size, colour or position")
    if intent.target is not None and not isinstance(intent.target, CaptionRef):
        raise _fail(
            "UNSUPPORTED",
            "Say which caption without a time or its words, for example 'make the caption "
            "bigger': if there are several, I will ask which one",
        )
    candidates = _caption_candidates(ctx)
    if not candidates:
        raise _fail("NOTHING_TO_TARGET", "There is no caption to change")
    picked = _pick(ctx, candidates, "Which caption do you mean?")
    if isinstance(picked, Clarification):
        return picked
    style = intent.style
    why = Provenance(
        instruction=ctx.instruction,
        matched=f"caption {picked.caption_id} '{picked.text}'",
        decided_by=f"answer={ctx.choice}" if ctx.choice else None,
    )
    new = Style(
        color=style.color,
        size=_step_size(picked.style.size, style.size),
        position=style.position,
    )
    return [OpStyle(caption_id=picked.caption_id, style=new, why=why)]


# ---------------- fillers (M6) ----------------
FILLER_WORDS = frozenset({"um", "umm", "uh", "uhh", "uhm", "er", "erm", "hmm"})  # always cut
FILLER_QUESTION = (
    "Is the phrase in [brackets] a filler: said without meaning, so cutting it changes nothing?"
)
FILLER_NEXT_TO_BLEEP = "FILLER_NEXT_TO_BLEEP"  # warning: kept, it touches a bleeped word
FILLER_TOO_SHORT = "FILLER_TOO_SHORT"  # warning: kept, it is under one frame
FILLERS_SURE = "o_fillers_sure"  # the answer 'only the um/uh/er'
_FILLERS_ALL = "o_fillers_"  # + the ids of the phrases shown: the answer 'all of them'


@dataclass(frozen=True)
class Filler:
    """One filler phrase still playing. Frames are ORIGINAL-time frames, edges included."""

    word_ids: tuple[str, ...]
    text: str  # as said, edge punctuation dropped: "Um", "you know"
    frames: tuple[int, int]
    played: int  # current output ms of its first word
    sentence: str  # the sentence it is in, for the question
    context: str  # that sentence with the phrase in [brackets], for the decider


@dataclass(frozen=True)
class FillerScan:
    sure: tuple[Filler, ...]  # um/uh/er: cut without asking
    ambiguous: tuple[Filler, ...]  # 'like', 'you know': cut only after the user sees them
    skipped: tuple[tuple[Filler, str], ...]  # (filler, warning code): kept, and the user is told


def _bleeped_frames(timeline: Timeline, view: TranscriptView) -> list[tuple[int, int]]:
    """Frame spans of every word under a bleep that is on in this timeline."""
    fps = Fraction(timeline.source.fps.num, timeline.source.fps.den)
    position = {w.word_id: i for i, w in enumerate(view.words)}
    spans: list[tuple[int, int]] = []
    for effect in timeline.audio_effects:
        if effect.kind != "bleep":
            continue
        first, last = position[effect.anchor.first_word], position[effect.anchor.last_word]
        for word in view.words[first : last + 1]:
            spans.append((ms_to_frame(word.start_ms, fps), ms_to_frame(word.end_ms, fps)))
    return spans


def _phrases(view: TranscriptView) -> list[tuple[int, int, bool]]:
    """(first, last, sure) word indexes of every filler phrase in the transcript."""
    tokens = [_token(w.text) for w in view.words]
    found: list[tuple[int, int, bool]] = []
    for i, token in enumerate(tokens):
        if token in FILLER_WORDS:
            found.append((i, i, True))
        elif token == "like":
            found.append((i, i, False))
        elif token == "you" and i + 1 < len(tokens) and tokens[i + 1] == "know":
            found.append((i, i + 1, False))
    return found


def filler_scan(timeline: Timeline, view: TranscriptView) -> FillerScan:
    """Every filler phrase still playing, sorted into sure, ambiguous and skipped.

    A cut takes the phrase's own frames. Words never overlap and ms_to_frame never goes down, so
    those frames cannot reach into a neighbour. Kept (skipped) instead of cut:
      FILLER_NEXT_TO_BLEEP  its frames overlap or share an edge with a bleeped word's frames:
                            cutting it would clip, or butt up against, what the bleep hides
      FILLER_TOO_SHORT      it is under one frame, so there is nothing a cut could take
    """
    fps = Fraction(timeline.source.fps.num, timeline.source.fps.den)
    words = view.words
    position = {w.word_id: i for i, w in enumerate(words)}
    sentence_at: dict[int, tuple[int, int, str]] = {}
    for s in view.sentences:
        first, last = position[s.first_word], position[s.last_word]
        for i in range(first, last + 1):
            sentence_at[i] = (first, last, s.text)
    bleeped = _bleeped_frames(timeline, view)
    sure: list[Filler] = []
    ambiguous: list[Filler] = []
    skipped: list[tuple[Filler, str]] = []
    for first, last, is_sure in _phrases(view):
        played = source_to_output(words[first].start_ms, timeline)
        if not played:
            continue  # already cut
        said = " ".join(w.text for w in words[first : last + 1])
        s_first, s_last, s_text = sentence_at.get(first, (first, last, said))
        context = " ".join(
            [w.text for w in words[s_first:first]]
            + [f"[{said}]"]
            + [w.text for w in words[last + 1 : s_last + 1]]
        )
        frames = (ms_to_frame(words[first].start_ms, fps), ms_to_frame(words[last].end_ms, fps))
        filler = Filler(
            word_ids=tuple(w.word_id for w in words[first : last + 1]),
            text=said.strip(",.!?;:\"'"),
            frames=frames,
            played=played[0],
            sentence=s_text,
            context=context,
        )
        if any(frames[0] <= end and start <= frames[1] for start, end in bleeped):
            skipped.append((filler, FILLER_NEXT_TO_BLEEP))
        elif frames[0] == frames[1]:
            skipped.append((filler, FILLER_TOO_SHORT))
        else:
            (sure if is_sure else ambiguous).append(filler)
    return FillerScan(tuple(sure), tuple(ambiguous), tuple(skipped))


def _whole_video_only(intent: Intent) -> None:
    """Fillers and pauses are found across the whole video. Live Groq often adds a vague target
    ('the filler words'): that still means the whole video."""
    if intent.target is not None and intent.target.kind not in ("whole_video", "vague"):
        raise _fail("UNSUPPORTED", f"'{intent.op}' works on the whole video only for now")


def filler_items(intent: Intent, timeline: Timeline, view: TranscriptView) -> list[tuple[str, str]]:
    """(id, sentence with the phrase marked) for every ambiguous phrase: what the decider is
    asked about, all in one call. The id is the phrase's first word id."""
    _whole_video_only(intent)
    return [(f.word_ids[0], f.context) for f in filler_scan(timeline, view).ambiguous]


def _filler_ops(
    ctx: _Ctx, intent: Intent, flagged: Sequence[str]
) -> list[Operation] | Clarification:
    """um/uh/er are cut. Ambiguous phrases the decider flagged (yes or unclear) are shown first:
    the answer 'all' carries their ids, so the cut set is exactly what the user saw."""
    _whole_video_only(intent)
    scan = filler_scan(ctx.timeline, ctx.view)
    by_id = {f.word_ids[0]: f for f in scan.ambiguous}
    chosen: list[Filler] = []
    if ctx.choice is None:
        shown = [by_id[i] for i in flagged if i in by_id]
        if shown:
            listing = ", ".join(f"{format_time(f.played)} '{clip(f.sentence)}'" for f in shown)
            sure = len(scan.sure)
            return Clarification(
                question=f"I found {sure} um/uh/er to remove. These may also be fillers: "
                f"{listing}. Remove them too?",
                options=[
                    Option(
                        option_id=_FILLERS_ALL + "_".join(f.word_ids[0] for f in shown),
                        label=f"Remove all {sure + len(shown)}",
                    ),
                    Option(option_id=FILLERS_SURE, label=f"Only the {sure} um/uh/er"),
                ],
                part_index=ctx.part_index,
            )
    elif ctx.choice != FILLERS_SURE:
        ids = re.findall(r"w_[0-9]+", ctx.choice.removeprefix(_FILLERS_ALL))
        if not ctx.choice.startswith(_FILLERS_ALL) or not ids or any(i not in by_id for i in ids):
            raise _fail("NOTHING_TO_TARGET", "That choice is not one of the options any more")
        chosen = [by_id[i] for i in ids]
    picked = [(f, "rule:filler_list") for f in scan.sure]
    picked += [(f, "decider.yes_no+answer") for f in chosen]
    if not picked:
        kept = (
            f" ({len(scan.skipped)} kept: next to a bleeped word or shorter than one frame)"
            if scan.skipped
            else ""
        )
        raise _fail("NOTHING_TO_TARGET", f"There are no filler words left to remove{kept}")
    ops: list[Operation] = []
    for filler, decided_by in sorted(picked, key=lambda p: p[0].frames):
        start, end = (frame_to_ms(frame, ctx.fps) for frame in filler.frames)
        word_start = ctx.view.words[ctx.position[filler.word_ids[0]]].start_ms
        word_end = ctx.view.words[ctx.position[filler.word_ids[-1]]].end_ms
        shift = max(abs(start - word_start), abs(end - word_end))
        why = Provenance(
            instruction=ctx.instruction,
            matched=filler.text,
            decided_by=decided_by,
            snapped_ms=shift or None,
        )
        ops.append(OpCut(src_ms=(start, end), why=why))
    return ops


# ---------------- pauses (A3b) ----------------
SHORT_PAUSE_MS = 250  # CLAUDE.md: silences are shortened to 250 ms
DEFAULT_MIN_SILENCE_MS = 1000  # "shorten the silences" with no length: pauses over 1 s
SILENCE_RULE = "rule:silence_over_"  # + "<ms>ms": the decided_by of a shortening cut
PAUSE_PROTECTED = "PAUSE_PROTECTED"  # warning: a pause over N was kept, it is protected
PAUSE_ALREADY_SHORTENED = "PAUSE_ALREADY_SHORTENED"  # warning: protected after it was shortened


@dataclass(frozen=True)
class _Pause:
    """A stretch of the CURRENT edit where no word plays, between two words that do."""

    after: int  # index of the last word before it
    out: tuple[int, int]  # current output ms
    pieces: tuple[Piece, ...]  # the original ms that play there, one piece per segment


def seconds(ms: int) -> str:
    """3000 -> '3', 1500 -> '1.5', 9525 -> '9.53' (display only, half up like every rounding)."""
    shown = (Decimal(ms) / 1000).quantize(Decimal("0.01"), ROUND_HALF_UP)
    return f"{shown}".rstrip("0").rstrip(".")


def _pause_text(ctx: _Ctx, after: int, length: int) -> str:
    said = ctx.view.words[after].text.strip(",.!?;:\"'")
    return f"the {seconds(length)} s pause after '{said}'"


def _pauses(ctx: _Ctx) -> list[_Pause]:
    """Every gap between words still playing, in output order. Measured on the output, so a
    pause that a cut filler joined to another counts as one."""
    spoken: list[tuple[int, int, int]] = []  # (out start, out end, word index)
    for seg in ctx.timeline.segments:
        for index, word in enumerate(ctx.view.words):
            low, high = max(word.start_ms, seg.src_in_ms), min(word.end_ms, seg.src_out_ms)
            if low < high:
                spoken.append(
                    (segment_out_ms(seg, low, ctx.fps), segment_out_ms(seg, high, ctx.fps), index)
                )
    pauses: list[_Pause] = []
    reached: tuple[int, int] | None = None  # (furthest output end so far, its word)
    for start, end, index in sorted(spoken):
        if reached is not None and start > reached[0]:
            out = (reached[0], start)
            pauses.append(_Pause(reached[1], out, _current_to_source(ctx, *out)))
        if reached is None or end >= reached[0]:
            reached = (end, index)
    return pauses


def min_silence_ms(intent: Intent) -> int:
    """The user's N in ms (default 1 s). Exact: Decimal, half up, no float maths."""
    if intent.min_silence_s is None:
        return DEFAULT_MIN_SILENCE_MS
    ms = int((Decimal(str(intent.min_silence_s)) * 1000).to_integral_value(ROUND_HALF_UP))
    if ms <= SHORT_PAUSE_MS:
        raise _fail(
            "UNSUPPORTED",
            f"Pauses are shortened to {SHORT_PAUSE_MS} ms, so only pauses longer than that can "
            "be shortened: give a length over 0.25 s",
        )
    return ms


def _protected(ctx: _Ctx) -> list[Piece]:
    return [
        op.src_ms
        for group in enabled_groups(ctx.history)
        for op in group.ops
        if isinstance(op, OpProtect)
    ]


def _long_pauses(ctx: _Ctx, intent: Intent) -> tuple[list[_Pause], list[_Pause], int]:
    """(pauses to shorten, protected pauses over N, N in ms)."""
    _whole_video_only(intent)
    least = min_silence_ms(intent)
    guarded = _protected(ctx)
    todo: list[_Pause] = []
    kept: list[_Pause] = []
    for pause in _pauses(ctx):
        if pause.out[1] - pause.out[0] <= least:
            continue
        hit = any(a < y and x < b for a, b in pause.pieces for x, y in guarded)
        (kept if hit else todo).append(pause)
    return todo, kept, least


def protected_pauses(
    intent: Intent, timeline: Timeline, view: TranscriptView, history: History
) -> list[str]:
    """How to name each pause over N that shortening skipped because it is protected."""
    ctx = _make_ctx(("", 0), timeline, view, history, lambda _: [], None, None)
    _, kept, _ = _long_pauses(ctx, intent)
    return [_pause_text(ctx, p.after, p.out[1] - p.out[0]) for p in kept]


def _silence_ops(ctx: _Ctx, intent: Intent) -> list[Operation]:
    """Each pause over N keeps 125 ms on each side: 250 ms are left, to the nearest frame."""
    todo, kept, least = _long_pauses(ctx, intent)
    half = SHORT_PAUSE_MS // 2
    ops: list[Operation] = []
    for pause in todo:
        start, end = pause.out
        pieces, shift = _snap_pieces(_current_to_source(ctx, start + half, end - half), ctx.fps)
        why = Provenance(
            instruction=ctx.instruction,
            matched=_pause_text(ctx, pause.after, end - start),
            decided_by=f"{SILENCE_RULE}{least}ms",
            snapped_ms=shift or None,
        )
        ops.extend(OpCut(src_ms=piece, why=why) for piece in pieces)
    if not ops:
        if kept:
            raise _fail(
                "NOTHING_TO_TARGET", f"The only pauses longer than {seconds(least)} s are protected"
            )
        raise _fail("NOTHING_TO_TARGET", f"No pause is longer than {seconds(least)} s")
    return ops


def _protect_ops(ctx: _Ctx, region: _Region) -> list[Operation]:
    """'Keep the pause after X': the ORIGINAL gap between X's last word and the word after it.
    A moment protects the gap it falls in; a range, every gap it touches. Stored in original
    time, so it still names the same pause after later cuts, and shortening checks it."""
    words = ctx.view.words
    gaps: list[int]
    if region.anchor is not None:
        gaps = [ctx.position[region.anchor[1]]]
    elif region.moment is not None:
        moment = region.moment
        gaps = [
            i for i in range(len(words) - 1) if words[i].end_ms <= moment < words[i + 1].start_ms
        ]
    else:
        gaps = [
            i
            for i in range(len(words) - 1)
            if any(words[i].end_ms < b and a < words[i + 1].start_ms for a, b in region.pieces)
        ]
    ops: list[Operation] = []
    for i in gaps:
        if i + 1 >= len(words):
            continue
        start, end = words[i].end_ms, words[i + 1].start_ms
        if ms_to_frame(end, ctx.fps) <= ms_to_frame(start, ctx.fps):
            continue  # under one frame: there is no pause to keep
        why = _why(ctx, region).model_copy(update={"matched": _pause_text(ctx, i, end - start)})
        ops.append(OpProtect(src_ms=(start, end), why=why))
    if not ops:
        if region.anchor is not None:
            said = words[ctx.position[region.anchor[1]]].text.strip(",.!?;:\"'")
            raise _fail("NOTHING_TO_TARGET", f"There is no pause after '{said}'")
        raise _fail("NOTHING_TO_TARGET", f"There is no pause at '{region.matched}'")
    return ops


# ---------------- vague cuts (A2b) ----------------
VAGUE_PAUSES = "o_vague_pauses"
VAGUE_FILLERS = "o_vague_fillers"
VAGUE_NONE = "o_vague_none"


def _played_ms(ctx: _Ctx, ops: Sequence[Operation]) -> int:
    """How much of the CURRENT video these cuts take, in output ms (a sped-up part counts as
    the time it plays now, not its original length)."""
    total = 0
    for op in ops:
        assert isinstance(op, OpCut)
        first, last = op.src_ms
        for seg in ctx.timeline.segments:
            low, high = max(first, seg.src_in_ms), min(last, seg.src_out_ms)
            if low < high:
                total += segment_out_ms(seg, high, ctx.fps) - segment_out_ms(seg, low, ctx.fps)
    return total


def _sure_filler_ops(ctx: _Ctx, intent: Intent) -> list[Operation]:
    found = _filler_ops(ctx, intent, ())
    assert isinstance(found, list)  # nothing is flagged, so there is nothing to ask
    return found


def _vague_cut_ops(ctx: _Ctx, intent: Intent) -> list[Operation] | Clarification:
    """'the boring part', 'make it shorter': no rule can find "boring", so we ask, offering what
    the pause rule (A3b) and the filler rule (M6, um/uh/er only) would cut, with what each saves.
    The chosen option runs through that rule's own code. Nothing left to offer: we say so."""
    plain = replace(ctx, choice=None)
    pauses = Intent.model_validate({"op": "remove_silences"})  # the rules' own defaults
    fillers = Intent.model_validate({"op": "remove_fillers"})
    if ctx.choice == VAGUE_PAUSES:
        return _silence_ops(plain, pauses)
    if ctx.choice == VAGUE_FILLERS:
        return _sure_filler_ops(plain, fillers)
    if ctx.choice == VAGUE_NONE:
        raise _fail("CANCELLED", "OK, nothing was changed: give a time or a quote to cut")
    if ctx.choice is not None:
        raise _fail("NOTHING_TO_TARGET", "That choice is not one of the options any more")

    options: list[Option] = []
    todo, _, least = _long_pauses(ctx, pauses)
    if todo:
        saved = _played_ms(ctx, _silence_ops(plain, pauses))
        noun = "pause" if len(todo) == 1 else "pauses"
        label = f"Shorten {len(todo)} {noun} over {seconds(least)} s (saves {seconds(saved)} s)"
        options.append(Option(option_id=VAGUE_PAUSES, label=label))
    sure = filler_scan(ctx.timeline, ctx.view).sure
    if sure:
        saved = _played_ms(ctx, _sure_filler_ops(plain, fillers))
        label = f"Remove {len(sure)} um/uh/er (saves {seconds(saved)} s)"
        options.append(Option(option_id=VAGUE_FILLERS, label=label))
    hint = getattr(intent.target, "hint", None)
    if not options:
        said = f" ('{hint}')" if hint else ""
        raise _fail(
            "NOTHING_TO_TARGET", f"I cannot tell which part you mean{said}: give a time or a quote"
        )
    options.append(Option(option_id=VAGUE_NONE, label="Neither: I'll give a time or a quote"))
    meant = f"'{hint}'" if hint else "that"
    return Clarification(
        question=f"I cannot tell which part {meant} means. Do one of these instead?",
        options=options,
        part_index=ctx.part_index,
    )


# ---------------- public entry points ----------------
def resolve_intent(
    intent: Intent,
    *,
    instruction: str,
    part_index: int,
    timeline: Timeline,
    view: TranscriptView,
    history: History,
    parse_time: Callable[[str], list[Span]],
    choice: str | None = None,
    scores: Mapping[str, float] | None = None,
    scored_by: Literal["decider", "embed"] = "decider",
    caption_offset: int = 0,
    music_offset: int = 0,
    flagged: Sequence[str] = (),
) -> list[Operation] | Clarification:
    """Intent -> Operations (each with a why), or a Clarification, or a LanguageError.

    `choice` is the option_id the user picked for THIS part; `scores` maps sentence ids to a
    score for the topic: the decider's 0..1 guess or, with `scored_by="embed"`, the cosine
    similarity of vectors made at intake; scored sentences are listed next to word hits;
    `caption_offset` / `music_offset` count captions / music that earlier parts of the same
    instruction already add; `flagged` are the ambiguous filler phrases (first word ids) the
    decider said may be fillers.
    Every time in the instruction means the timeline BEFORE this instruction: `timeline` is that.
    """
    if intent.op not in _HANDLED:
        raise _fail("UNSUPPORTED", f"'{intent.op}' is not supported yet")
    ctx = _make_ctx(
        (instruction, part_index), timeline, view, history, parse_time, choice, scores, scored_by
    )
    if intent.op == "assign_role":
        return _role_ops(ctx, intent)
    if intent.op == "style_caption":
        return _style_caption_ops(ctx, intent)
    if intent.op == "auto_caption":
        return _auto_caption_ops(ctx, intent, caption_offset)
    if intent.op == "music":
        return _music_ops(ctx, intent, music_offset)
    if intent.op == "remove_fillers":
        return _filler_ops(ctx, intent, flagged)
    if intent.op == "remove_silences":
        return _silence_ops(ctx, intent)
    if intent.op == "cut" and (intent.target is None or intent.target.kind == "vague"):
        return _vague_cut_ops(ctx, intent)
    if intent.op == "speed" and intent.factor is None and intent.factor_mode == "relative":
        return _faster_ops(ctx, intent)
    factor = _speed_factor(intent) if intent.op == "speed" else None
    point_ok = intent.op in ("caption", "protect_pause")  # a moment is enough for these
    region = _region(ctx, intent.target, intent.op, want_range=not point_ok)
    # after the place, so "a caption at 5:00" on a shorter video says the time is the problem
    if intent.op == "caption" and not (intent.text or "").strip():
        raise _fail("UNSUPPORTED", "Say what the caption should say")
    if isinstance(region, Clarification):
        return region
    if intent.op == "cut":
        return _cut_ops(ctx, region, region.pieces, "That part is shorter than one frame")
    if intent.op == "keep_only":
        return _keep_only_ops(ctx, region)
    if intent.op == "speed" and factor is not None:
        return _speed_ops(ctx, region, *factor)
    if intent.op in ("mute", "bleep"):
        return _mute_ops(ctx, region, "bleep" if intent.op == "bleep" else "mute")
    if intent.op == "reorder":
        return _reorder_ops(ctx, intent, region)
    if intent.op == "protect_pause":
        return _protect_ops(ctx, region)
    return _caption_ops(ctx, intent, region, caption_offset)


_BEGINNING = {"intro", "beginning", "start", "opening"}  # "put the intro back"
_NOT_CONTENT = {
    "the", "a", "an", "that", "this", "it", "my", "one", "ones", "edit", "edits", "change",
    "changes", "again", "please", "of", "to", "i", "me", "part", "bit",
}  # fmt: skip
_GROUP_NOUN = {
    "cut": "cut", "speed": "speed change", "reorder": "move", "mute": "mute", "bleep": "bleep",
    "caption": "caption", "style_caption": "caption style", "protect_pause": "protected pause",
    "music": "music edit", "assign_role": "role",
}  # fmt: skip


def _counted_groups(n: int, group_type: GroupType | None) -> str:
    noun = _GROUP_NOUN[group_type] if group_type is not None else "edit"
    return f"There is only 1 {noun}" if n == 1 else f"There are only {n} {noun}s"


def resolve_edit_ref(
    target: EditRef,
    *,
    instruction: str,
    part_index: int,
    history: History,
    choice: str | None = None,
) -> str | Clarification:
    """Which edit group does 'the intro' / 'the second-to-last cut' mean? Returns its group_id.

    Only switched-on groups can be meant (restore switches one off). The parser's fields decide
    first: `group_type` keeps the groups holding that op ('the cut', 'what I removed' = cut, so
    keep_only, fillers and pauses count), then `ordinal` counts among them (-2 = second-to-last)
    and the hint is not read. Without an ordinal the hint's content words are looked up in each
    remaining group's instruction and in what its operations matched; when none match, 'the
    intro' / 'the beginning' means a group that cut the start of the video, and with a group_type
    every group of that type is left ('the cut'). Several matches become a Clarification: the
    most recent is never assumed.
    """
    groups = sorted((g for g in history.groups if g.enabled), key=lambda g: g.seq)
    if not groups:
        raise _fail("NOTHING_TO_TARGET", "There is no edit to point at")
    if target.group_type is not None:
        groups = [g for g in groups if any(op.op == target.group_type for op in g.ops)]
        if not groups:
            noun = _GROUP_NOUN[target.group_type]
            raise _fail("NOTHING_TO_TARGET", f"There is no {noun} to point at ('{target.hint}')")
    options = _group_options(groups)
    if choice is not None:
        return _choose_group(options, choice, part_index)
    if target.ordinal is not None:
        index = target.ordinal - 1 if target.ordinal > 0 else len(groups) + target.ordinal
        if target.ordinal == 0 or not 0 <= index < len(groups):
            raise _fail("NOTHING_TO_TARGET", _counted_groups(len(groups), target.group_type))
        return groups[index].group_id

    words = re.findall(r"[a-z0-9']+", target.hint.lower())
    content = {w for w in words if w not in _NOT_CONTENT}
    if target.group_type is not None:  # the word naming the kind is the field, not content
        content -= {target.group_type, *_GROUP_NOUN[target.group_type].split()}
    if content:
        matched = [
            (option_id, label, g)
            for option_id, label, g in options
            if content & set(_group_words(g))
        ]
        if not matched and content & _BEGINNING:
            matched = [(oid, label, g) for oid, label, g in options if _cuts_the_beginning(g)]
        if not matched and target.group_type is not None:  # "the cut": every one of that type
            matched = options
        if not matched:
            raise _fail("NOTHING_TO_TARGET", f"No edit mentions '{target.hint}'")
    else:  # "that", "it": the only edit, or ask
        matched = options
    return _choose_group(matched, None, part_index)


def music_groups(history: History) -> list[EditGroup]:
    """Switched-on groups that put music in, oldest first. Found by op, not by wording."""
    return [
        group
        for group in sorted(history.groups, key=lambda g: g.seq)
        if group.enabled and any(isinstance(op, OpMusic) for op in group.ops)
    ]


def resolve_music_ref(
    target: MusicRef,
    *,
    instruction: str,
    part_index: int,
    history: History,
    choice: str | None = None,
) -> str | Clarification:
    """Which group does 'the music' mean? Returns its group_id ('add a soundtrack' counts too)."""
    groups = music_groups(history)
    if not groups:
        raise _fail("NOTHING_TO_TARGET", f"There is no music in the video ('{target.hint}')")
    return _choose_group(_group_options(groups), choice, part_index, "Which music do you mean?")


_GroupOption = tuple[str, str, EditGroup]


def _group_options(groups: Sequence[EditGroup]) -> list[_GroupOption]:
    """Options labelled with each edit's own words; the same words twice ("Remove 0:30-0:40"
    sent again) get their edit number, so the user can tell which is which."""
    said = [clip(g.instruction) for g in groups]
    return [
        (f"o_{g.group_id}", f"{label} (edit {g.seq})" if said.count(label) > 1 else label, g)
        for g, label in zip(groups, said, strict=True)
    ]


def _choose_group(
    options: Sequence[_GroupOption],
    choice: str | None,
    part_index: int,
    question: str = "Which edit do you mean?",
) -> str | Clarification:
    """The answer given earlier, else the only option, else a question."""
    if choice is not None:
        for option_id, _, group in options:
            if option_id == choice:
                return group.group_id
        raise _fail("NOTHING_TO_TARGET", "That choice is not one of the options any more")
    if len(options) == 1:
        return options[0][2].group_id
    return Clarification(
        question=question,
        options=[Option(option_id=oid, label=label) for oid, label, _ in options],
        part_index=part_index,
    )


def _cuts_the_beginning(group: EditGroup) -> bool:
    """Did this group remove the start of the video?

    Brief step 5: "put the intro back" after "Cut the first 30 seconds". Ops store ORIGINAL
    milliseconds (`OpCut.src_ms`), so the group itself is enough: no replay is needed.
    """
    # Only cuts remove video (keep_only is stored as OpCuts too); a speed-up of the start does
    # not take the intro away. Exactly 0 ms: a cut from the start cannot snap any earlier.
    return any(isinstance(op, OpCut) and op.src_ms[0] == 0 for op in group.ops)


def _group_words(group: EditGroup) -> list[str]:
    text = [group.instruction] + [op.why.matched or "" for op in group.ops]
    return re.findall(r"[a-z0-9']+", " ".join(text).lower())
