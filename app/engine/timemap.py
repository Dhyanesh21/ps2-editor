"""Time mapping (M2, M4): original time <-> output time on a finished Timeline.

Pure: no I/O, clock or randomness. Nothing here is stored; the answers always come from the
segments, so they stay right after any undo, restore or later edit.
"""

from fractions import Fraction

from app.engine.models import Segment, Timeline


class TimeMapError(Exception):
    """A time that cannot be mapped. `code` is listed in the README error table."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def frame_to_ms(frame: int, fps: Fraction) -> int:
    """Output frame -> ms, round half up, integers only."""
    return (2 * frame * 1000 * fps.denominator + fps.numerator) // (2 * fps.numerator)


def ms_to_frame(ms: int, fps: Fraction) -> int:
    """Original-time ms -> frame number, round half up, integers only."""
    # frames = ms * num / (1000 * den); floor(x + 1/2) = (2 * ms * num + 1000 * den) // (2000 * den)
    return (2 * ms * fps.numerator + 1000 * fps.denominator) // (2000 * fps.denominator)


def _src_offset(out_offset_ms: int, num: int, den: int) -> int:
    """Speed inverse: ms played on output -> ms of original it covers. Half up, integers only."""
    # At speed num/den, out_offset_ms of output covers out_offset_ms * num / den of the original
    # (2x: 7500 ms of output = 15000 ms of source). floor(x + 1/2) as one integer division:
    return (2 * out_offset_ms * num + den) // (2 * den)


def _out_offset(src_offset_ms: int, num: int, den: int) -> int:
    """Speed forward: ms of original -> ms played on output (source / speed), half up."""
    return (2 * src_offset_ms * den + num) // (2 * num)


def _out_start_ms(seg: Segment, fps: Fraction) -> int:
    return frame_to_ms(seg.out_in_frame, fps)


def _out_end_ms(seg: Segment, fps: Fraction) -> int:
    return frame_to_ms(seg.out_out_frame, fps)


def segment_out_ms(seg: Segment, src_ms: int, fps: Fraction) -> int:
    """Where original moment `src_ms` plays inside THIS segment, in output ms. Unlike
    source_to_output, the segment's own end maps to its end, not to the next segment."""
    return _out_start_ms(seg, fps) + _out_offset(
        src_ms - seg.src_in_ms, seg.speed.num, seg.speed.den
    )


def source_to_output(src_ms: int, timeline: Timeline) -> list[int]:
    """Where an original moment plays, in output ms. Empty if it was cut.

    A moment on a segment edge belongs to the segment that starts there. A reorder that played the
    same moment twice would give two answers, in output order.
    """
    fps = Fraction(timeline.source.fps.num, timeline.source.fps.den)
    found = [
        _out_start_ms(seg, fps) + _out_offset(src_ms - seg.src_in_ms, seg.speed.num, seg.speed.den)
        for seg in timeline.segments
        if seg.src_in_ms <= src_ms < seg.src_out_ms
    ]
    return sorted(found)


def output_to_source(out_ms: int, timeline: Timeline) -> int:
    """Which original moment plays at this output time (this is how 'current time' becomes original)."""
    fps = Fraction(timeline.source.fps.num, timeline.source.fps.den)
    for seg in timeline.segments:
        start = _out_start_ms(seg, fps)
        if start <= out_ms < _out_end_ms(seg, fps):
            return seg.src_in_ms + _src_offset(out_ms - start, seg.speed.num, seg.speed.den)
    raise TimeMapError("OUT_OF_RANGE")
