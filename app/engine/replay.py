"""Replay (M2, M4): enabled edit groups + the untouched original -> Timeline.

Pure: no I/O, clock or randomness.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from fractions import Fraction
from typing import Literal

from app.engine.models import (
    CaptionStyle,
    Duration,
    EditGroup,
    OpCaption,
    OpCut,
    OpMusic,
    OpMute,
    OpProtect,
    OpReorder,
    OpSpeed,
    OpStyle,
    Rational,
    Segment,
    Source,
    Style,
    Timeline,
    TimelineCaption,
    TimelineWarning,
    WordAnchor,
)
from app.engine.timemap import frame_to_ms


class ReplayError(Exception):
    """A group that cannot be replayed. `code` is listed in the README error table."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class _Seg:
    """A piece of the original in play order. Whole ms in ORIGINAL time; frames come later."""

    src_in_ms: int
    src_out_ms: int
    speed: Fraction


def _apply_cut(segs: list[_Seg], start: int, end: int) -> list[_Seg]:
    """Remove original range [start, end) from every segment it touches."""
    kept: list[_Seg] = []
    for seg in segs:
        if seg.src_out_ms <= start or seg.src_in_ms >= end:
            kept.append(seg)  # untouched
            continue
        if seg.src_in_ms < start:
            kept.append(replace(seg, src_out_ms=start))  # left piece survives
        if seg.src_out_ms > end:
            kept.append(replace(seg, src_in_ms=end))  # right piece survives
        # a segment fully inside [start, end) adds nothing
    return kept


def _ms_to_frame(ms: int, fps: Fraction) -> int:
    """Original-time ms -> frame number, round half up, integers only."""
    # frames = ms * num / (1000 * den); floor(x + 1/2) = (2 * ms * num + 1000 * den) // (2000 * den)
    return (2 * ms * fps.numerator + 1000 * fps.denominator) // (2000 * fps.denominator)


@dataclass(frozen=True)
class _Caption:
    """A caption as the ops describe it: anchored to words, never to an output time."""

    caption_id: str
    group_id: str
    kind: Literal["caption", "auto_caption"]
    first_word: str
    last_word: str
    text: str
    style: CaptionStyle


def _caption_style(style: Style, base: CaptionStyle | None = None) -> CaptionStyle:
    """Overlay the fields `style` sets on `base`. Relative sizes must be resolved before replay."""
    fields = style.model_dump(exclude_none=True)
    if fields.get("size") in ("bigger", "smaller"):
        raise ReplayError("UNRESOLVED_RELATIVE_SIZE")
    return (base or CaptionStyle()).model_copy(update=fields)


def _apply_speed(segs: list[_Seg], start: int, end: int, speed: Fraction) -> list[_Seg]:
    """Give original range [start, end) a speed. Later wins: it replaces any earlier speed there."""
    result: list[_Seg] = []
    for seg in segs:
        if seg.src_out_ms <= start or seg.src_in_ms >= end:
            result.append(seg)
            continue
        if seg.src_in_ms < start:
            result.append(replace(seg, src_out_ms=start))
        result.append(
            replace(
                seg,
                src_in_ms=max(seg.src_in_ms, start),
                src_out_ms=min(seg.src_out_ms, end),
                speed=speed,
            )
        )
        if seg.src_out_ms > end:
            result.append(replace(seg, src_in_ms=end))
    return result


def _split_at(segs: list[_Seg], ms: int) -> list[_Seg]:
    """Cut any segment that strictly contains original time `ms` into two, keeping its speed."""
    result: list[_Seg] = []
    for seg in segs:
        if seg.src_in_ms < ms < seg.src_out_ms:
            result.append(replace(seg, src_out_ms=ms))
            result.append(replace(seg, src_in_ms=ms))
        else:
            result.append(seg)
    return result


def _apply_reorder(segs: list[_Seg], start: int, end: int, after_ms: int | None) -> list[_Seg]:
    """Move original range [start, end) so it plays right after the segment ending at `after_ms`.

    `after_ms` None means the start of the video. If that moment was cut, the block goes after the
    nearest kept segment that ends before it.
    """
    if after_ms is not None and start < after_ms < end:
        raise ReplayError("REORDER_INTO_SELF")
    split = _split_at(_split_at(segs, start), end)
    inside = [s.src_in_ms >= start and s.src_out_ms <= end for s in split]
    block = [s for s, hit in zip(split, inside, strict=True) if hit]
    rest = [s for s, hit in zip(split, inside, strict=True) if not hit]
    if after_ms is None:
        return block + rest
    rest = _split_at(rest, after_ms)
    before = [i for i, s in enumerate(rest) if s.src_out_ms <= after_ms]
    if not before:
        return block + rest
    at = max(before, key=lambda i: rest[i].src_out_ms) + 1
    return rest[:at] + block + rest[at:]


def _word_ms(words: Mapping[str, tuple[int, int]], word_id: str) -> tuple[int, int]:
    if word_id not in words:
        raise ReplayError("UNKNOWN_WORD")
    return words[word_id]


def _merge(segs: list[_Seg]) -> list[_Seg]:
    """Join neighbours that are contiguous in the original and play at the same speed.

    Without this a speed edit leaves needless edges, and each edge would be rounded to frames.
    """
    merged: list[_Seg] = []
    for seg in segs:
        last = merged[-1] if merged else None
        if last and last.src_out_ms == seg.src_in_ms and last.speed == seg.speed:
            merged[-1] = replace(last, src_out_ms=seg.src_out_ms)
        else:
            merged.append(seg)
    return merged


def _out_frames(src_in_frame: int, src_out_frame: int, speed: Fraction) -> int:
    """Frames a segment lasts on output: (source frames) / speed, round half up, integers only."""
    return (2 * (src_out_frame - src_in_frame) * speed.denominator + speed.numerator) // (
        2 * speed.numerator
    )


def _find_segment(segments: list[Segment], frame: int, *, end: bool) -> Segment | None:
    """The segment a source frame belongs to. A start frame is in [in, out); an end frame in (in, out]."""
    for seg in segments:
        if end and seg.src_in_frame < frame <= seg.src_out_frame:
            return seg
        if not end and seg.src_in_frame <= frame < seg.src_out_frame:
            return seg
    return None


def _out_frame(seg: Segment, frame: int) -> int:
    speed = Fraction(seg.speed.num, seg.speed.den)
    return seg.out_in_frame + _out_frames(seg.src_in_frame, frame, speed)


def _min_display_frames(fps: Fraction) -> int:
    """0.7 s in frames, rounded UP: it is a minimum, so it may never come out shorter."""
    return (7 * fps.numerator + 10 * fps.denominator - 1) // (10 * fps.denominator)


def _place_captions(
    captions: Mapping[str, _Caption],
    segments: list[Segment],
    fps: Fraction,
    words: Mapping[str, tuple[int, int]],
    word_order: Sequence[str],
) -> list[TimelineCaption]:
    """Find each caption's output span from its words: first alive word in, last alive word out."""
    placed: list[TimelineCaption] = []
    for cap in sorted(captions.values(), key=lambda c: c.caption_id):
        if cap.first_word not in word_order or cap.last_word not in word_order:
            raise ReplayError("UNKNOWN_WORD")
        ids = word_order[word_order.index(cap.first_word) : word_order.index(cap.last_word) + 1]
        alive = []
        for word_id in ids:
            start_ms, end_ms = _word_ms(words, word_id)
            start_frame = _ms_to_frame(start_ms, fps)
            seg = _find_segment(segments, start_frame, end=False)
            if seg:
                alive.append((seg, start_frame, _ms_to_frame(end_ms, fps)))
        out_in = out_out = None
        extended = False
        if alive:
            first_seg, first_frame, _ = alive[0]
            last_seg, _, last_end = alive[-1]
            out_in = _out_frame(first_seg, first_frame)
            end_seg = _find_segment(segments, last_end, end=True)
            # a word cut part-way keeps the end of the segment its start is in
            out_out = max(
                out_in, _out_frame(end_seg, last_end) if end_seg else last_seg.out_out_frame
            )
            # stretch the end to the minimum, never past the end of its segment (or the video)
            stretched = min(out_in + _min_display_frames(fps), (end_seg or last_seg).out_out_frame)
            if stretched > out_out:
                out_out, extended = stretched, True
        placed.append(
            TimelineCaption(
                caption_id=cap.caption_id,
                group_id=cap.group_id,
                kind=cap.kind,
                anchor=WordAnchor(first_word=cap.first_word, last_word=cap.last_word),
                text=cap.text,
                style=cap.style,
                status="hidden" if not alive else "shown" if len(alive) == len(ids) else "partial",
                out_in_frame=out_in,
                out_out_frame=out_out,
                min_display_extended=extended,
            )
        )
    return placed


def _to_timeline(
    source: Source,
    transcript_sha256: str,
    segs: list[_Seg],
    groups: Sequence[EditGroup],
    captions: Mapping[str, _Caption],
    warnings: list[TimelineWarning],
    words: Mapping[str, tuple[int, int]],
    word_order: Sequence[str],
) -> Timeline:
    """The only place ms become frames: one half-up rounding per segment edge, then integer sums."""
    fps = Fraction(source.fps.num, source.fps.den)
    segments: list[Segment] = []
    cursor = 0
    for seg in _merge(segs):
        frame_in = _ms_to_frame(seg.src_in_ms, fps)
        frame_out = _ms_to_frame(seg.src_out_ms, fps)
        length = _out_frames(frame_in, frame_out, seg.speed)
        if length == 0:
            # Less than one frame on the source or the output: nothing to render, and Segment
            # needs frames >= 1. Words inside it count as cut. A dropped piece loses < 1 frame.
            # TODO(3.3): the resolver should snap cut edges to frame boundaries so this is rare.
            warnings.append(
                TimelineWarning(
                    code="SUB_FRAME_SEGMENT_DROPPED",
                    message=f"original {seg.src_in_ms}-{seg.src_out_ms} ms is under one frame",
                )
            )
            continue
        segments.append(
            Segment(
                seg_id=f"s{len(segments) + 1:03d}",
                src_in_ms=seg.src_in_ms,
                src_out_ms=seg.src_out_ms,
                src_in_frame=frame_in,
                src_out_frame=frame_out,
                speed=Rational(num=seg.speed.numerator, den=seg.speed.denominator),
                out_in_frame=cursor,
                out_out_frame=cursor + length,
            )
        )
        cursor += length
    return Timeline(
        schema_version="1.0",
        source=source,
        transcript_sha256=transcript_sha256,
        time_policy="current_output",
        segments=segments,
        captions=_place_captions(captions, segments, fps, words, word_order),
        audio_effects=[],
        music=[],
        applied_groups=[g.group_id for g in groups],
        duration=Duration(out_frames=cursor, ms=frame_to_ms(cursor, fps)),
        warnings=warnings,
    )


def replay(
    source: Source,
    transcript_sha256: str,
    words: Mapping[str, tuple[int, int]],
    word_order: Sequence[str],
    groups: Sequence[EditGroup],
) -> Timeline:
    segs = [_Seg(0, source.duration_ms, Fraction(1))]
    captions: dict[str, _Caption] = {}
    warnings: list[TimelineWarning] = []
    enabled = sorted((g for g in groups if g.enabled), key=lambda g: g.seq)
    for group in enabled:
        for op in group.ops:
            match op:
                case OpCut():
                    segs = _apply_cut(segs, *op.src_ms)
                case OpSpeed():
                    segs = _apply_speed(segs, *op.src_ms, Fraction(op.num, op.den))
                case OpReorder():
                    start = _word_ms(words, op.block.first_word)[0]
                    end = _word_ms(words, op.block.last_word)[1]
                    after = None if op.after_word is None else _word_ms(words, op.after_word)[1]
                    segs = _apply_reorder(segs, start, end, after)
                case OpCaption():
                    captions[op.caption_id] = _Caption(
                        caption_id=op.caption_id,
                        group_id=group.group_id,
                        kind=op.kind,
                        first_word=op.anchor.first_word,
                        last_word=op.anchor.last_word,
                        text=op.text,
                        style=_caption_style(op.style),
                    )
                case OpStyle():
                    target = captions.get(op.caption_id)
                    if target is None:  # its caption's group is off, so there is nothing to style
                        warnings.append(
                            TimelineWarning(
                                code="STYLE_TARGET_MISSING",
                                message=f"{op.caption_id} is not in this timeline",
                                group_id=group.group_id,
                            )
                        )
                    else:
                        captions[op.caption_id] = replace(
                            target, style=_caption_style(op.style, target.style)
                        )
                case OpMute() | OpProtect() | OpMusic():
                    pass  # not a timing edit; handled in a later step
    return _to_timeline(
        source, transcript_sha256, segs, enabled, captions, warnings, words, word_order
    )
