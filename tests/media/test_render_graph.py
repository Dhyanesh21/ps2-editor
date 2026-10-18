"""Render graph (M5): the filter graph is built from the timeline's own frame numbers.

No ffmpeg runs here; the strings are worked out by hand.
"""

from fractions import Fraction
from pathlib import Path

import pytest

from app.engine.models import (
    Duration,
    Rational,
    Segment,
    Source,
    Timeline,
)
from app.media.render import (
    atempo_chain,
    build_filter_complex,
    fmt_seconds,
    frame_seconds,
    render_args,
)

NTSC = Fraction(30000, 1001)


def _segment(
    n: int, src_in: int, src_out: int, out_in: int, out_out: int, speed: tuple[int, int] = (1, 1)
) -> Segment:
    return Segment(
        seg_id=f"s{n:03d}",
        src_in_ms=0,
        src_out_ms=1,
        src_in_frame=src_in,
        src_out_frame=src_out,
        speed=Rational(num=speed[0], den=speed[1]),
        out_in_frame=out_in,
        out_out_frame=out_out,
    )


def _timeline(segments: list[Segment], fps: tuple[int, int] = (30000, 1001)) -> Timeline:
    frames = segments[-1].out_out_frame
    return Timeline(
        schema_version="1.0",
        source=Source(
            source_id="src_test",
            sha256="b" * 64,
            duration_ms=10_000,
            fps=Rational(num=fps[0], den=fps[1]),
            width=160,
            height=120,
            has_audio=True,
            vfr_normalised=False,
        ),
        transcript_sha256="a" * 64,
        time_policy="current_output",
        segments=segments,
        captions=[],
        audio_effects=[],
        music=[],
        applied_groups=[],
        duration=Duration(out_frames=frames, ms=0),
        warnings=[],
    )


@pytest.mark.parametrize(
    ("speed", "factors"),
    [
        (Fraction(1), []),
        (Fraction(2), ["2"]),
        (Fraction(4), ["2", "2"]),
        (Fraction(3), ["2", "3/2"]),
        (Fraction(1, 2), ["1/2"]),
        (Fraction(1, 4), ["1/2", "1/2"]),
        (Fraction(1, 3), ["1/2", "2/3"]),
        (Fraction(3, 2), ["3/2"]),
    ],
)
def test_atempo_chain_stays_in_range_and_multiplies_back_to_the_speed(
    speed: Fraction, factors: list[str]
) -> None:
    assert atempo_chain(speed) == factors
    product = Fraction(1)
    for factor in factors:
        product *= Fraction(factor)
        assert Fraction(1, 2) <= Fraction(factor) <= 2
    assert product == speed


def test_a_frame_is_converted_to_time_with_exact_fraction_arithmetic() -> None:
    assert frame_seconds(30, NTSC) == Fraction(1001, 1000)
    assert frame_seconds(1, NTSC) == Fraction(1001, 30000)
    assert frame_seconds(0, NTSC) == 0


def test_seconds_are_written_with_nine_decimals_and_no_float() -> None:
    assert fmt_seconds(Fraction(1001, 1000)) == "1.001000000"
    assert fmt_seconds(Fraction(1001, 30000)) == "0.033366667"  # 1/3 of a ns kept, half up
    assert fmt_seconds(Fraction(0)) == "0.000000000"


def test_video_is_trimmed_by_frame_number_not_by_time() -> None:
    graph = build_filter_complex(_timeline([_segment(1, 90, 150, 0, 60)]), has_audio=False)
    assert "trim=start_frame=90:end_frame=150" in graph.filter_complex
    assert "trim=end_frame=60" in graph.filter_complex  # the timeline's own output length


def test_speed_is_applied_with_the_integer_ratio() -> None:
    graph = build_filter_complex(
        _timeline([_segment(1, 0, 60, 0, 30, speed=(2, 1)), _segment(2, 60, 70, 30, 40, (1, 3))]),
        has_audio=False,
    )
    assert "setpts=(PTS-STARTPTS)*1/2" in graph.filter_complex
    assert "setpts=(PTS-STARTPTS)*3/1" in graph.filter_complex


def test_audio_is_cut_to_exactly_the_length_of_its_video() -> None:
    graph = build_filter_complex(_timeline([_segment(1, 30, 90, 0, 60)]), has_audio=True)
    assert "atrim=start=1.001000000:end=3.003000000" in graph.filter_complex
    assert "atrim=duration=2.002000000" in graph.filter_complex
    assert "apad=whole_dur=2.002000000" in graph.filter_complex


def test_fades_are_only_at_joins() -> None:
    segments = [
        _segment(1, 0, 30, 0, 30),
        _segment(2, 60, 90, 30, 60),
        _segment(3, 120, 150, 60, 90),
    ]
    text = build_filter_complex(_timeline(segments), has_audio=True).filter_complex
    assert text.count("afade=t=in") == 2  # segments 2 and 3
    assert text.count("afade=t=out") == 2  # segments 1 and 2
    assert "afade=t=in:st=0:d=0.010" in text


def test_one_segment_has_no_fades_and_no_split() -> None:
    text = build_filter_complex(
        _timeline([_segment(1, 0, 30, 0, 30)]), has_audio=True
    ).filter_complex
    assert "afade" not in text
    assert "split" not in text
    assert "concat=n=1:v=1:a=1" in text


def test_there_is_exactly_one_concat_and_one_graph() -> None:
    segments = [_segment(i + 1, i * 60, i * 60 + 30, i * 30, i * 30 + 30) for i in range(5)]
    graph = build_filter_complex(_timeline(segments), has_audio=True)
    assert graph.filter_complex.count("concat=") == 1
    assert "[0:v]split=5" in graph.filter_complex
    assert "asplit=5" in graph.filter_complex


def test_no_audio_source_makes_a_video_only_graph() -> None:
    graph = build_filter_complex(_timeline([_segment(1, 0, 30, 0, 30)]), has_audio=False)
    assert graph.audio_label is None
    for word in ("atrim", "atempo", "apad", "afade", "asplit"):
        assert word not in graph.filter_complex


def test_the_audio_alignment_filter_is_applied_once_before_the_split() -> None:
    graph = build_filter_complex(
        _timeline([_segment(1, 0, 30, 0, 30), _segment(2, 60, 90, 30, 60)]),
        has_audio=True,
        align_filter="adelay=500:all=1",
    )
    assert graph.filter_complex.count("adelay=500:all=1") == 1
    assert graph.filter_complex.index("adelay") < graph.filter_complex.index("asplit")


def test_the_command_re_encodes_and_never_copies_streams() -> None:
    graph = build_filter_complex(_timeline([_segment(1, 0, 30, 0, 30)]), has_audio=True)
    args = render_args(graph, Path("in.mp4"), Path("out.mp4"), Path("graph.txt"))
    assert "copy" not in args
    assert "libx264" in args
    assert "aac" in args
    assert "-filter_complex_script" in args  # a long graph must not travel as one argument
