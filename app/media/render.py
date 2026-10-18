"""Render (M5): a Timeline and the working video -> one MP4, from ONE ffmpeg filter graph.

Every number in the graph comes from the Timeline's own integer frames (`Segment.src_in_frame`,
`src_out_frame`, `out_in_frame`, `out_out_frame`, `speed`). Nothing is rounded here: video is cut
by frame number, and audio is cut at the exact `Fraction` time of the same frames, written out
as a decimal finer than one audio sample. Each audio piece is then forced to the length of its
video piece, so the two streams cannot drift apart at a join.

The streams are always re-encoded. `-c copy` can only cut on keyframes, so a cut would land up to
a few seconds from the frame the timeline names.
"""

from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from app.engine.models import Segment, Timeline
from app.media.captions import subtitles_filter
from app.media.normalise import _run_ffmpeg, alignment_filter
from app.media.probe import DEFAULT_TIMEOUT_S

FADE = Fraction(1, 100)  # 10 ms audio fade at each join, so a cut never clicks
_NS = 10**9


@dataclass(frozen=True)
class FilterGraph:
    filter_complex: str
    video_label: str
    audio_label: str | None  # None: the source has no audio


@dataclass(frozen=True)
class RenderResult:
    out_path: Path
    args: list[str]  # the exact ffmpeg arguments, for the manifest and for tests
    graph: FilterGraph


def frame_seconds(frame: int, fps: Fraction) -> Fraction:
    """The time a frame starts, exactly. A frame is `1 / fps` seconds, so no rounding happens."""
    return Fraction(frame) / fps


def fmt_seconds(seconds: Fraction) -> str:
    """Decimal seconds with 9 places (1 ns), half up, integers only.

    atrim/apad only take decimal seconds, and a frame at 29.97 fps is a repeating fraction.
    1 ns is about 20 000 times finer than one 48 kHz sample, so this is a spelling of the exact
    value, not a decision about where the frame is.
    """
    ns = (2 * seconds.numerator * _NS + seconds.denominator) // (2 * seconds.denominator)
    return f"{ns // _NS}.{ns % _NS:09d}"


def atempo_chain(speed: Fraction) -> list[str]:
    """atempo only accepts 0.5-2 per filter, so 4x is `2,2` and 0.25x is `1/2,1/2`.

    Factors are written as integer ratios (ffmpeg evaluates them), never as floats.
    """
    factors: list[Fraction] = []
    while speed > 2:
        factors.append(Fraction(2))
        speed /= 2
    while speed < Fraction(1, 2):
        factors.append(Fraction(1, 2))
        speed *= 2
    if speed != 1:
        factors.append(speed)
    return [str(f) for f in factors]


def _video_chain(seg: Segment, label: str, out: str, fps: Fraction) -> str:
    length = seg.out_out_frame - seg.out_in_frame
    return (
        f"[{label}]trim=start_frame={seg.src_in_frame}:end_frame={seg.src_out_frame},"
        f"setpts=(PTS-STARTPTS)*{seg.speed.den}/{seg.speed.num},"
        f"fps=fps={fps.numerator}/{fps.denominator},"
        f"trim=end_frame={length},setpts=PTS-STARTPTS[{out}]"
    )


def _audio_chain(
    seg: Segment, label: str, out: str, fps: Fraction, *, first: bool, last: bool
) -> str:
    length = frame_seconds(seg.out_out_frame - seg.out_in_frame, fps)
    start = fmt_seconds(frame_seconds(seg.src_in_frame, fps))
    end = fmt_seconds(frame_seconds(seg.src_out_frame, fps))
    steps = [f"atrim=start={start}:end={end}", "asetpts=PTS-STARTPTS"]
    steps += [f"atempo={factor}" for factor in atempo_chain(Fraction(seg.speed.num, seg.speed.den))]
    # Whatever speed and rounding did to the piece, it is exactly as long as its video.
    steps += [f"atrim=duration={fmt_seconds(length)}", f"apad=whole_dur={fmt_seconds(length)}"]
    fade = min(FADE, length / 2)
    if not first:
        steps.append(f"afade=t=in:st=0:d={fmt_seconds(fade)}")
    if not last:
        steps.append(f"afade=t=out:st={fmt_seconds(length - fade)}:d={fmt_seconds(fade)}")
    return f"[{label}]{','.join(steps)}[{out}]"


def build_filter_complex(
    timeline: Timeline,
    *,
    has_audio: bool,
    align_filter: str | None = None,
    ass_path: Path | None = None,
) -> FilterGraph:
    """One graph for the whole edit: trim each segment, join them with a single concat.

    `align_filter` puts the audio on the video clock (`normalise.alignment_filter`), the same
    shift intake applied before it counted frames. `ass_path` burns captions in after the
    concat, so their times are output times (what the timeline's caption frames are).
    """
    fps = Fraction(timeline.source.fps.num, timeline.source.fps.den)
    segments = timeline.segments
    count = len(segments)
    parts: list[str] = []

    if count == 1:
        parts.append("[0:v]null[v0]")
    else:
        parts.append(f"[0:v]split={count}" + "".join(f"[v{i}]" for i in range(count)))
    if has_audio:
        prefix = f"{align_filter}," if align_filter else ""
        if count == 1:
            parts.append(f"[0:a]{prefix}anull[a0]")
        else:
            parts.append(f"[0:a]{prefix}asplit={count}" + "".join(f"[a{i}]" for i in range(count)))

    joined = []
    for i, seg in enumerate(segments):
        parts.append(_video_chain(seg, f"v{i}", f"sv{i}", fps))
        joined.append(f"[sv{i}]")
        if has_audio:
            parts.append(
                _audio_chain(seg, f"a{i}", f"sa{i}", fps, first=i == 0, last=i == count - 1)
            )
            joined.append(f"[sa{i}]")

    streams = "v=1:a=1" if has_audio else "v=1:a=0"
    video_out = "[vc]" if ass_path else "[v]"
    outputs = f"{video_out}[a]" if has_audio else video_out
    parts.append(f"{''.join(joined)}concat=n={count}:{streams}{outputs}")
    if ass_path:
        parts.append(f"[vc]{subtitles_filter(ass_path)}[v]")
    return FilterGraph(";\n".join(parts), "v", "a" if has_audio else None)


def render_args(graph: FilterGraph, src: Path, out: Path, script: Path) -> list[str]:
    """The ffmpeg arguments. The graph travels in a file: a long edit (hundreds of cuts) would
    not fit in one command-line argument."""
    args = [
        "-i",
        f"file:{src}",
        "-filter_complex_script",
        str(script),
        "-map",
        f"[{graph.video_label}]",
    ]
    if graph.audio_label:
        args += ["-map", f"[{graph.audio_label}]"]
    args += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p"]
    if graph.audio_label:
        args += ["-c:a", "aac"]
    args += ["-fps_mode", "passthrough", "-movflags", "+faststart", f"file:{out}"]
    return args


def render(
    timeline: Timeline,
    working_video: Path,
    out_path: Path,
    *,
    audio_offset_ms: int = 0,
    ass_path: Path | None = None,
    timeout_s: int = DEFAULT_TIMEOUT_S,
) -> RenderResult:
    """Render `timeline` from `working_video` (the constant-frame-rate copy intake counted on).

    `audio_offset_ms` is the working video's `ProbeResult.audio_offset_ms` when intake aligned
    the audio (`normalise.needs_alignment`), else 0. `ass_path` is a file from
    `captions.to_ass` to burn in.
    """
    if out_path.resolve() == working_video.resolve() or (
        out_path.exists() and out_path.samefile(working_video)
    ):
        raise ValueError("refusing to write over the source video")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    graph = build_filter_complex(
        timeline,
        has_audio=timeline.source.has_audio,
        align_filter=alignment_filter(audio_offset_ms),
        ass_path=ass_path,
    )
    script = out_path.with_name(out_path.name + ".graph.txt")
    script.write_text(graph.filter_complex)
    args = render_args(graph, working_video, out_path, script)
    try:
        _run_ffmpeg(args, timeout_s)
    finally:
        script.unlink(missing_ok=True)
    return RenderResult(out_path, args, graph)
