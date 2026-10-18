"""Render (M5): a Timeline and the working video -> one MP4, from ONE ffmpeg filter graph.

Every number in the graph comes from the Timeline's own integer frames (`Segment.src_in_frame`,
`src_out_frame`, `out_in_frame`, `out_out_frame`, `speed`). Nothing is rounded here: video is cut
by frame number, and audio is cut at the exact `Fraction` time of the same frames, written out
as a decimal finer than one audio sample. Each audio piece is then forced to the length of its
video piece, so the two streams cannot drift apart at a join.

The streams are always re-encoded. `-c copy` can only cut on keyframes, so a cut would land up to
a few seconds from the frame the timeline names.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from app.engine.models import AnchorPlacement, Music, Segment, Timeline
from app.media.audio_fx import (
    BLOCK,
    RAMP,
    WORK_RATE,
    bleep_source,
    effect_spans,
    expr_seconds,
    mute_filters,
)
from app.media.captions import subtitles_filter
from app.media.music import duck_filter
from app.media.normalise import _run_ffmpeg, alignment_filter
from app.media.probe import DEFAULT_TIMEOUT_S

VIDEO_CODEC = "libx264"
VIDEO_PRESET = "veryfast"
VIDEO_CRF = 18
AUDIO_CODEC = "aac"
FADE = Fraction(1, 100)  # 10 ms audio fade at each join, so a cut never clicks
_NS = 10**9


@dataclass(frozen=True)
class MusicInput:
    """One music track: its Timeline entry, the audio file, and (for anchor placement) the
    output frames it plays over. replay() does not give those frames yet, so the caller does."""

    music: Music
    wav: Path
    span_frames: tuple[int, int] | None = None


@dataclass(frozen=True)
class FilterGraph:
    filter_complex: str
    video_label: str
    audio_label: str | None  # None: the source has no audio
    extra_inputs: tuple[Path, ...] = ()  # music files, ffmpeg inputs 1, 2, ...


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


def _audio_stage(
    timeline: Timeline, fps: Fraction, music_inputs: Sequence[MusicInput]
) -> list[str]:
    """Mute, bleep and music on the joined audio `[ac]`, producing `[a]`.

    Runs after the concat, so every span is an output frame span. The speech (with bleeps) is
    also the sidechain that ducks the music.
    """
    mutes, bleeps = effect_spans(timeline)
    total = fmt_seconds(frame_seconds(timeline.duration.out_frames, fps))
    chain = [f"aresample={WORK_RATE}"]
    if mutes or bleeps:  # bleeps silence the speech under them, like a mute
        chain += [f"asetnsamples=n={BLOCK}:p=0", *mute_filters(mutes + bleeps, fps)]
    parts = [f"[ac]{','.join(chain)}[sp]"]
    speech = "sp"

    tone = bleep_source(bleeps, fps, total)
    if tone:
        parts.append(f"{tone}[bl]")
        parts.append(f"[{speech}][bl]amix=inputs=2:normalize=0:duration=first[sb]")
        speech = "sb"

    ducked = [m for m in music_inputs if m.music.duck.enabled and m.music.duck.depth_db < 0]
    if music_inputs:
        outs = "[bed]" + "".join(f"[key{i}]" for i in range(len(ducked)))
        parts.append(f"[{speech}]asplit={len(ducked) + 1}{outs}")
    keys = iter(range(len(ducked)))
    mixed = ["[bed]"]
    for i, item in enumerate(music_inputs):
        music = item.music
        # Pad endlessly before the compressor and cut to the video's length AFTER it. A trim
        # before sidechaincompress ends its main input early, and the compressor then stops
        # emitting at a point that varies from run to run (seen on ffmpeg 8.0: 3.2-3.7 s of 4 s).
        steps = [f"aresample={WORK_RATE}", "apad", f"volume={music.gain_db}dB"]
        if isinstance(music.placement, AnchorPlacement):
            if item.span_frames is None:
                raise ValueError(
                    f"anchor placement of {music.music_id} needs its output frames "
                    "(music_spans): the timeline does not carry them yet"
                )
            start, end = (expr_seconds(f, fps) for f in item.span_frames)
            ramp = f"{RAMP.numerator}/{RAMP.denominator}"
            gate = f"clip(min((t-{start})/({ramp}),({end}-t)/({ramp})),0,1)"
            steps += [f"asetnsamples=n={BLOCK}:p=0", f"volume=eval=frame:volume='{gate}'"]
        parts.append(f"[{i + 1}:a]{','.join(steps)}[g{i}]")
        if item in ducked:
            parts.append(f"[g{i}][key{next(keys)}]{duck_filter(music.duck)}[c{i}]")
            parts.append(f"[c{i}]atrim=duration={total}[m{i}]")
        else:
            parts.append(f"[g{i}]atrim=duration={total}[m{i}]")
        mixed.append(f"[m{i}]")
    if music_inputs:
        parts.append(f"{''.join(mixed)}amix=inputs={len(mixed)}:normalize=0:duration=first[x]")
        speech = "x"
    parts.append(f"[{speech}]anull[a]")
    return parts


def build_filter_complex(
    timeline: Timeline,
    *,
    has_audio: bool,
    align_filter: str | None = None,
    ass_path: Path | None = None,
    music_inputs: Sequence[MusicInput] = (),
) -> FilterGraph:
    """One graph for the whole edit: trim each segment, join them with a single concat.

    `align_filter` puts the audio on the video clock (`normalise.alignment_filter`), the same
    shift intake applied before it counted frames. `ass_path` burns captions in after the
    concat, so their times are output times (what the timeline's caption frames are).
    Mute and bleep spans (`timeline.audio_effects`) and `music_inputs` are mixed in after the
    concat as well; see `_audio_stage`.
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

    mixing = has_audio and bool(music_inputs or any(effect_spans(timeline)))
    if music_inputs and not has_audio:
        raise ValueError("music needs a source with an audio track")
    streams = "v=1:a=1" if has_audio else "v=1:a=0"
    video_out = "[vc]" if ass_path else "[v]"
    audio_out = "[ac]" if mixing else "[a]"
    outputs = f"{video_out}{audio_out}" if has_audio else video_out
    parts.append(f"{''.join(joined)}concat=n={count}:{streams}{outputs}")
    if ass_path:
        parts.append(f"[vc]{subtitles_filter(ass_path)}[v]")
    if mixing:
        parts += _audio_stage(timeline, fps, music_inputs)
    return FilterGraph(
        ";\n".join(parts),
        "v",
        "a" if has_audio else None,
        tuple(item.wav for item in music_inputs),
    )


def render_args(graph: FilterGraph, src: Path, out: Path, script: Path) -> list[str]:
    """The ffmpeg arguments. The graph travels in a file: a long edit (hundreds of cuts) would
    not fit in one command-line argument."""
    args = ["-i", f"file:{src}"]
    for extra in graph.extra_inputs:  # music files are inputs 1, 2, ... in graph order
        args += ["-i", f"file:{extra}"]
    args += ["-filter_complex_script", str(script), "-map", f"[{graph.video_label}]"]
    if graph.audio_label:
        args += ["-map", f"[{graph.audio_label}]"]
    args += ["-c:v", VIDEO_CODEC, "-preset", VIDEO_PRESET, "-crf", str(VIDEO_CRF)]
    args += ["-pix_fmt", "yuv420p"]
    if graph.audio_label:
        args += ["-c:a", AUDIO_CODEC]
    args += ["-fps_mode", "passthrough", "-movflags", "+faststart", f"file:{out}"]
    return args


def render(
    timeline: Timeline,
    working_video: Path,
    out_path: Path,
    *,
    audio_offset_ms: int = 0,
    ass_path: Path | None = None,
    music_files: Mapping[str, Path] | None = None,
    music_spans: Mapping[str, tuple[int, int]] | None = None,
    timeout_s: int = DEFAULT_TIMEOUT_S,
) -> RenderResult:
    """Render `timeline` from `working_video` (the constant-frame-rate copy intake counted on).

    `audio_offset_ms` is the working video's `ProbeResult.audio_offset_ms` when intake aligned
    the audio (`normalise.needs_alignment`), else 0. `ass_path` is a file from
    `captions.to_ass` to burn in. `music_files` maps each `Music.music_id` in the timeline to
    its audio file; `music_spans` gives the output frames of anchor-placed music.
    """
    if out_path.resolve() == working_video.resolve() or (
        out_path.exists() and out_path.samefile(working_video)
    ):
        raise ValueError("refusing to write over the source video")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    files = music_files or {}
    spans = music_spans or {}
    missing = [m.music_id for m in timeline.music if m.music_id not in files]
    if missing:
        raise ValueError(f"no audio file for music {', '.join(missing)}")
    graph = build_filter_complex(
        timeline,
        has_audio=timeline.source.has_audio,
        align_filter=alignment_filter(audio_offset_ms),
        ass_path=ass_path,
        music_inputs=[
            MusicInput(m, files[m.music_id], spans.get(m.music_id)) for m in timeline.music
        ],
    )
    script = out_path.with_name(out_path.name + ".graph.txt")
    script.write_text(graph.filter_complex)
    args = render_args(graph, working_video, out_path, script)
    try:
        _run_ffmpeg(args, timeout_s)
    finally:
        script.unlink(missing_ok=True)
    return RenderResult(out_path, args, graph)


def render_preview(src: Path, dest: Path, *, timeout_s: int = DEFAULT_TIMEOUT_S) -> Path:
    """A small copy of a finished render for quick viewing: at most 720 px tall, lower quality.

    Made from the render itself, so it carries the same burned-in captions and the same sync.
    """
    if dest.resolve() == src.resolve():
        raise ValueError("refusing to write over the render")
    dest.parent.mkdir(parents=True, exist_ok=True)
    args = ["-i", f"file:{src}", "-vf", "scale=-2:min(720\\,ih)"]
    args += ["-c:v", VIDEO_CODEC, "-preset", VIDEO_PRESET, "-crf", "28", "-pix_fmt", "yuv420p"]
    args += ["-c:a", AUDIO_CODEC, "-movflags", "+faststart", f"file:{dest}"]
    _run_ffmpeg(args, timeout_s)
    return dest
