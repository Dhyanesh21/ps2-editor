"""Replay (M2, M4): enabled edit groups + the untouched original -> Timeline.

Pure: no I/O, clock or randomness.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from fractions import Fraction
from typing import Literal

from app.engine.models import (
    AnchorPlacement,
    AudioEffect,
    CaptionStyle,
    Duck,
    Duration,
    EditGroup,
    Music,
    MusicAsset,
    OpCaption,
    OpCut,
    OpMusic,
    OpMute,
    OpProtect,
    OpReorder,
    OpRole,
    OpSpeed,
    OpStyle,
    OutSpan,
    Rational,
    Segment,
    Source,
    Style,
    Timeline,
    TimelineCaption,
    TimelineWarning,
    WholeVideoPlacement,
    WordAnchor,
)
from app.engine.timemap import frame_to_ms, ms_to_frame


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


@dataclass(frozen=True)
class _Effect:
    """A mute or bleep waiting for its output frames, which depend on the final segments."""

    effect_id: str
    group_id: str
    kind: Literal["mute", "bleep"]
    first_word: str
    last_word: str


GENERATED_LICENCE = "generated by this system"
UNDECLARED_LICENCE = "licence not declared"


def _anchor_ids(first_word: str, last_word: str, word_order: Sequence[str]) -> Sequence[str]:
    if first_word not in word_order or last_word not in word_order:
        raise ReplayError("UNKNOWN_WORD")
    return word_order[word_order.index(first_word) : word_order.index(last_word) + 1]


def _place_effects(
    effects: Sequence[_Effect],
    segments: list[Segment],
    fps: Fraction,
    words: Mapping[str, tuple[int, int]],
    word_order: Sequence[str],
) -> list[AudioEffect]:
    """Output frames of each effect: every word's overlap with every segment it still plays in.

    Edges use the same ms_to_frame and _out_frame as captions, so there is no new rounding.
    Spans that touch in the output are joined, so a bleep over two words has no gap between them.
    """
    placed: list[AudioEffect] = []
    for effect in effects:
        spans: list[tuple[int, int]] = []
        for word_id in _anchor_ids(effect.first_word, effect.last_word, word_order):
            start_ms, end_ms = _word_ms(words, word_id)
            start_frame, end_frame = ms_to_frame(start_ms, fps), ms_to_frame(end_ms, fps)
            for seg in segments:
                low, high = max(start_frame, seg.src_in_frame), min(end_frame, seg.src_out_frame)
                if low < high and _out_frame(seg, low) < _out_frame(seg, high):
                    spans.append((_out_frame(seg, low), _out_frame(seg, high)))
        joined: list[tuple[int, int]] = []
        for start, end in sorted(spans):
            if joined and start <= joined[-1][1]:
                joined[-1] = (joined[-1][0], max(joined[-1][1], end))
            else:
                joined.append((start, end))
        placed.append(
            AudioEffect(
                effect_id=effect.effect_id,
                group_id=effect.group_id,
                kind=effect.kind,
                anchor=WordAnchor(first_word=effect.first_word, last_word=effect.last_word),
                out_spans=[OutSpan(out_in_frame=a, out_out_frame=b) for a, b in joined],
            )
        )
    return placed


def _music(op: OpMusic, group_id: str, number: int, word_order: Sequence[str]) -> Music:
    """A Music entry from its op. Anchor-placed music keeps its anchor; the Timeline has no
    field for its output frames yet (docs/HANDOFF.md)."""
    placement: WholeVideoPlacement | AnchorPlacement
    if op.placement == "whole_video":
        placement = WholeVideoPlacement(whole_video=True)
    else:
        _anchor_ids(op.placement.first_word, op.placement.last_word, word_order)
        placement = AnchorPlacement(
            anchor=WordAnchor(first_word=op.placement.first_word, last_word=op.placement.last_word)
        )
    return Music(
        music_id=f"mu_{group_id[2:]}_{number}",
        group_id=group_id,
        asset=MusicAsset(
            uri=f"asset:{op.asset_sha256}",
            sha256=op.asset_sha256,
            licence=UNDECLARED_LICENCE if op.generated_seed is None else GENERATED_LICENCE,
            ai_generated=op.generated_seed is not None,
        ),
        placement=placement,
        gain_db=op.gain_db,
        duck=Duck(
            enabled=op.duck_db != 0,
            depth_db=0.0 if op.duck_db == 0 else -abs(op.duck_db),  # never -0.0 in the hash
            attack_ms=None,
            release_ms=None,
        ),
    )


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
    placed = [
        _place_caption(cap, segments, fps, words, word_order)
        for cap in sorted(captions.values(), key=lambda c: c.caption_id)
    ]
    # ADR-0016: an auto caption's 0.7 s stretch stops where the next auto caption starts
    starts = sorted(
        {c.out_in_frame for c in placed if c.kind == "auto_caption" and c.out_in_frame is not None}
    )
    result = []
    for cap in placed:
        if cap.kind == "auto_caption" and cap.min_display_extended and cap.out_in_frame is not None:
            after = cap.out_in_frame
            limit = next((s for s in starts if s > after), None)
            if limit is not None and cap.out_out_frame is not None and cap.out_out_frame > limit:
                cap = _place_caption(
                    captions[cap.caption_id], segments, fps, words, word_order, limit
                )
        result.append(cap)
    return result


def _place_caption(
    cap: _Caption,
    segments: list[Segment],
    fps: Fraction,
    words: Mapping[str, tuple[int, int]],
    word_order: Sequence[str],
    limit: int | None = None,
) -> TimelineCaption:
    """One caption's span, its end stretched to the 0.7 s minimum but never past `limit`."""
    if cap.first_word not in word_order or cap.last_word not in word_order:
        raise ReplayError("UNKNOWN_WORD")
    ids = word_order[word_order.index(cap.first_word) : word_order.index(cap.last_word) + 1]
    alive = []
    for word_id in ids:
        start_ms, end_ms = _word_ms(words, word_id)
        start_frame = ms_to_frame(start_ms, fps)
        seg = _find_segment(segments, start_frame, end=False)
        if seg:
            alive.append((seg, start_frame, ms_to_frame(end_ms, fps)))
    out_in = out_out = None
    extended = False
    if alive:
        first_seg, first_frame, _ = alive[0]
        last_seg, _, last_end = alive[-1]
        out_in = _out_frame(first_seg, first_frame)
        end_seg = _find_segment(segments, last_end, end=True)
        # a word cut part-way keeps the end of the segment its start is in
        out_out = max(out_in, _out_frame(end_seg, last_end) if end_seg else last_seg.out_out_frame)
        # stretch the end to the minimum, never past the end of its segment (or the video)
        stretched = min(out_in + _min_display_frames(fps), (end_seg or last_seg).out_out_frame)
        if limit is not None:
            stretched = min(stretched, limit)
        if stretched > out_out:
            out_out, extended = stretched, True
    return TimelineCaption(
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


def _to_timeline(
    source: Source,
    transcript_sha256: str,
    segs: list[_Seg],
    groups: Sequence[EditGroup],
    captions: Mapping[str, _Caption],
    warnings: list[TimelineWarning],
    words: Mapping[str, tuple[int, int]],
    word_order: Sequence[str],
    effects: Sequence[_Effect] = (),
    music: Sequence[Music] = (),
) -> Timeline:
    """The only place ms become frames: one half-up rounding per segment edge, then integer sums."""
    fps = Fraction(source.fps.num, source.fps.den)
    segments: list[Segment] = []
    cursor = 0
    for seg in _merge(segs):
        frame_in = ms_to_frame(seg.src_in_ms, fps)
        frame_out = ms_to_frame(seg.src_out_ms, fps)
        length = _out_frames(frame_in, frame_out, seg.speed)
        if length == 0:
            # Less than one frame on the source or the output: nothing to render, and Segment
            # needs frames >= 1. Words inside it count as cut. A dropped piece loses < 1 frame.
            # The resolver snaps cut edges to frames (resolver.snap_ms), so this is rare.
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
        audio_effects=_place_effects(effects, segments, fps, words, word_order),
        music=list(music),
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
    effects: list[_Effect] = []
    music: list[Music] = []
    warnings: list[TimelineWarning] = []
    enabled = sorted((g for g in groups if g.enabled), key=lambda g: g.seq)
    for group in enabled:
        # ids are numbered inside the group, so toggling another group never renames them
        group_effects = group_music = 0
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
                case OpMute():
                    group_effects += 1
                    effects.append(
                        _Effect(
                            effect_id=f"fx_{group.group_id[2:]}_{group_effects}",
                            group_id=group.group_id,
                            kind=op.op,
                            first_word=op.anchor.first_word,
                            last_word=op.anchor.last_word,
                        )
                    )
                case OpMusic():
                    group_music += 1
                    music.append(_music(op, group.group_id, group_music, word_order))
                case OpProtect():
                    pass  # only keeps a pause from being shortened; it changes nothing on output
                case OpRole():
                    pass  # says who the host or guest is, for later instructions; no frame moves
    return _to_timeline(
        source,
        transcript_sha256,
        segs,
        enabled,
        captions,
        warnings,
        words,
        word_order,
        effects,
        music,
    )
