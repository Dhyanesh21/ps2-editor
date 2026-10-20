"""Captions (M2, M5): timeline captions -> ASS for burn-in, SRT and VTT for export.

A caption's times come from its output frames, which replay() already computed from its words.
"""

import subprocess
from fractions import Fraction
from pathlib import Path

import pytest

from app.engine.models import (
    Anchor,
    CaptionStyle,
    Duration,
    EditGroup,
    OpCaption,
    OpCut,
    Provenance,
    Rational,
    Source,
    Style,
    Timeline,
    TimelineCaption,
    WordAnchor,
)
from app.engine.replay import replay
from app.engine.timemap import frame_to_ms
from app.media.captions import (
    PRESETS,
    ass_centiseconds,
    subtitles_filter,
    to_ass,
    to_srt,
    to_vtt,
    visible_captions,
)
from app.media.render import render
from tests.fixtures import media

WHY = Provenance(instruction="test")


def _caption(
    n: int,
    text: str = "Hello",
    *,
    status: str = "shown",
    frames: tuple[int, int] | None = (30, 60),
    style: CaptionStyle | None = None,
) -> TimelineCaption:
    return TimelineCaption(
        caption_id=f"cap_{n:04d}",
        group_id="g_0001",
        anchor=WordAnchor(first_word="w_0001", last_word="w_0001"),
        text=text,
        style=style or CaptionStyle(),
        status=status,  # type: ignore[arg-type]
        out_in_frame=None if status == "hidden" else (frames or (0, 0))[0],
        out_out_frame=None if status == "hidden" else (frames or (0, 0))[1],
    )


def _timeline(captions: list[TimelineCaption], fps: tuple[int, int] = (30000, 1001)) -> Timeline:
    from app.engine.models import Segment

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
        segments=[
            Segment(
                seg_id="s001",
                src_in_ms=0,
                src_out_ms=10_000,
                src_in_frame=0,
                src_out_frame=300,
                speed=Rational(num=1, den=1),
                out_in_frame=0,
                out_out_frame=300,
            )
        ],
        captions=captions,
        audio_effects=[],
        music=[],
        applied_groups=[],
        duration=Duration(out_frames=300, ms=10_010),
        warnings=[],
    )


def _dialogues(ass: str) -> list[str]:
    return [line for line in ass.splitlines() if line.startswith("Dialogue:")]


# ---------- which captions are written ----------
def test_hidden_captions_are_skipped_everywhere() -> None:
    timeline = _timeline([_caption(1, "Shown"), _caption(2, "Gone", status="hidden")])
    ass, srt, vtt = to_ass(timeline, "social").text, to_srt(timeline), to_vtt(timeline)
    assert [c.text for c in visible_captions(timeline)] == ["Shown"]
    for out in (ass, srt, vtt):
        assert "Shown" in out
        assert "Gone" not in out


def test_partial_captions_are_written() -> None:
    timeline = _timeline([_caption(1, "Half", status="partial")])
    assert len(_dialogues(to_ass(timeline, "social").text)) == 1
    assert "Half" in to_srt(timeline)


def test_no_captions_gives_valid_empty_files() -> None:
    timeline = _timeline([_caption(1, status="hidden")])
    assert _dialogues(to_ass(timeline, "podcast").text) == []
    assert to_srt(timeline) == ""
    assert to_vtt(timeline).strip() == "WEBVTT"


def test_captions_are_written_in_time_order() -> None:
    timeline = _timeline([_caption(1, "Second", frames=(90, 120)), _caption(2, "First")])
    srt = to_srt(timeline)
    assert srt.index("First") < srt.index("Second")


# ---------- presets and styles ----------
def test_there_are_two_presets_and_they_differ() -> None:
    assert set(PRESETS) == {"social", "podcast"}
    assert PRESETS["social"] != PRESETS["podcast"]


def test_the_preset_sets_the_look_when_the_caption_has_no_style() -> None:
    timeline = _timeline([_caption(1)])
    social = _dialogues(to_ass(timeline, "social").text)[0]
    podcast = _dialogues(to_ass(timeline, "podcast").text)[0]
    assert social != podcast


@pytest.mark.parametrize(
    ("position", "tag"), [("bottom", r"\an2"), ("middle", r"\an5"), ("top", r"\an8")]
)
def test_position_maps_to_an_ass_alignment(position: str, tag: str) -> None:
    style = CaptionStyle(position=position)  # type: ignore[arg-type]
    line = _dialogues(to_ass(_timeline([_caption(1, style=style)]), "social").text)[0]
    assert tag in line


def test_size_is_a_share_of_the_video_height_and_grows_with_the_step() -> None:
    sizes = []
    for step in ("s", "m", "l", "xl"):
        style = CaptionStyle(size=step)  # type: ignore[arg-type]
        line = _dialogues(to_ass(_timeline([_caption(1, style=style)]), "social").text)[0]
        sizes.append(int(line.split(r"\fs")[1].split("\\")[0].split("}")[0]))
    assert sizes == sorted(sizes)
    assert len(set(sizes)) == 4
    assert sizes[-1] < 120  # never taller than the 120 px frame


@pytest.mark.parametrize(
    ("color", "ass"),
    [
        ("red", "&H0000FF&"),
        ("#00ff00", "&H00FF00&"),
        ("#FF8000", "&H0080FF&"),
        ("white", "&HFFFFFF&"),
    ],
)
def test_colors_are_written_as_ass_bgr(color: str, ass: str) -> None:
    line = _dialogues(
        to_ass(_timeline([_caption(1, style=CaptionStyle(color=color))]), "social").text
    )[0]
    assert rf"\c{ass}" in line


def test_an_unknown_color_falls_back_to_the_preset_and_says_so() -> None:
    result = to_ass(_timeline([_caption(1, style=CaptionStyle(color="chartreuse-ish"))]), "social")
    assert [w.code for w in result.warnings] == ["CAPTION_COLOR_UNKNOWN"]
    assert "chartreuse" not in result.text
    assert r"\c&H" not in _dialogues(result.text)[0]  # the style line already has the preset color


def test_a_caption_style_beats_the_preset() -> None:
    plain = _dialogues(to_ass(_timeline([_caption(1)]), "social").text)[0]
    styled = _dialogues(
        to_ass(_timeline([_caption(1, style=CaptionStyle(size="s"))]), "social").text
    )[0]
    assert plain != styled


def test_the_script_uses_the_video_size_as_its_canvas() -> None:
    ass = to_ass(_timeline([_caption(1)]), "podcast").text
    assert "PlayResX: 160" in ass
    assert "PlayResY: 120" in ass


# ---------- escaping ----------
def test_ass_text_cannot_open_an_override_block_or_break_a_line() -> None:
    line = _dialogues(to_ass(_timeline([_caption(1, "a {\\i1} b\nc\\d")]), "social").text)[0]
    text = line.split("}", 1)[1]  # after our own tag block
    assert "\\{" in text and "\\}" in text  # braces are shown, not parsed
    assert "\\N" in text  # the newline became an ASS line break
    assert "\\i1" not in text and "\\d" not in text  # no backslash can start a tag
    assert "\n" not in line  # the file stays one line per caption


def test_vtt_escapes_markup_and_srt_drops_blank_lines() -> None:
    timeline = _timeline([_caption(1, "Tom & <b>Jerry</b>\n\nagain")])
    assert "Tom &amp; &lt;b&gt;Jerry&lt;/b&gt;" in to_vtt(timeline)
    cue = to_srt(timeline).strip().split("\n")
    assert "" not in cue[2:]  # a blank line would end the cue early


# ---------- times ----------
@pytest.mark.parametrize("fps", [(24000, 1001), (30000, 1001), (30, 1), (25, 1), (60000, 1001)])
def test_ass_times_are_never_after_the_exact_frame_time(fps: tuple[int, int]) -> None:
    rate = Fraction(*fps)
    for frame in range(5000):
        exact = Fraction(frame) / rate
        written = Fraction(ass_centiseconds(frame, rate), 100)
        assert written <= exact  # never late: the frame itself shows the caption
        if frame:
            assert written > Fraction(frame - 1) / rate  # never early: the frame before does not


def test_ass_start_and_end_use_the_output_frames() -> None:
    line = _dialogues(to_ass(_timeline([_caption(1, frames=(30, 60))]), "social").text)[0]
    assert line.startswith("Dialogue: 0,0:00:01.00,0:00:02.00,")  # 1.001 s -> 1.00, 2.002 s -> 2.00


def test_srt_and_vtt_use_the_engines_ms_rule() -> None:
    timeline = _timeline([_caption(1, frames=(31, 61))])
    fps = Fraction(30000, 1001)
    start, end = frame_to_ms(31, fps), frame_to_ms(61, fps)  # 1034 ms, 2035 ms
    assert f"00:00:01,{start % 1000:03d} --> 00:00:02,{end % 1000:03d}" in to_srt(timeline)
    assert f"00:00:01.{start % 1000:03d} --> 00:00:02.{end % 1000:03d}" in to_vtt(timeline)


# ---------- the filter ----------
def test_the_subtitles_filter_escapes_both_levels() -> None:
    # level 1 (option value): \ ' :   level 2 (filter graph): \ ' [ ] , ;
    text = subtitles_filter(Path("/tmp/a b/c:d,e[f]'g.ass"))
    assert text == r"subtitles=filename=/tmp/a b/c\\:d\,e\[f\]\\\'g.ass"


# ---------- burned in ----------
def _words() -> dict[str, tuple[int, int]]:
    return {f"w_{i + 1:04d}": (i * 1001, (i + 1) * 1001) for i in range(8)}


def _captioned(fps: tuple[int, int]) -> Timeline:
    block = 30 * 1000 * fps[1] // fps[0]
    words = {f"w_{i + 1:04d}": (i * block, (i + 1) * block) for i in range(8)}
    groups = [
        EditGroup(
            group_id="g_0001",
            seq=1,
            instruction="x",
            ops=[OpCut(src_ms=(0, words["w_0003"][1]), why=WHY)],  # first three blocks go
        ),
        EditGroup(
            group_id="g_0002",
            seq=2,
            instruction="y",
            ops=[
                OpCaption(
                    caption_id="cap_0001",
                    anchor=Anchor(first_word="w_0005", last_word="w_0005"),
                    text="WWWW",
                    style=Style(size="xl", position="middle"),
                    why=WHY,
                )
            ],
        ),
    ]
    source = Source(
        source_id="src_test",
        sha256="b" * 64,
        duration_ms=8 * block,
        fps=Rational(num=fps[0], den=fps[1]),
        width=160,
        height=120,
        has_audio=True,
        vfr_normalised=False,
    )
    return replay(source, "a" * 64, words, list(words), groups)


def _frames_with_text(path: Path) -> list[int]:
    done = subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-an", "-pix_fmt", "gray",
         "-f", "rawvideo", "-"],
        capture_output=True, check=True, timeout=120,
    )  # fmt: skip
    size = 160 * 120
    raw = done.stdout
    return [n for n in range(len(raw) // size) if max(raw[n * size : (n + 1) * size]) > 200]


@pytest.mark.parametrize("fps", [(30000, 1001), (30, 1)], ids=["29.97", "30"])
def test_burned_caption_appears_on_its_first_frame_after_a_cut(
    fps: tuple[int, int], clip_dir: Path
) -> None:
    timeline = _captioned(fps)
    cap = timeline.captions[0]
    assert cap.out_in_frame == 30  # w_0005 starts at source frame 120; 90 frames were cut before it
    clip = media.make_black_clip(clip_dir / f"black_{fps[0]}.mp4", frames=240, fps=fps)
    ass = clip_dir / f"cap_{fps[0]}.ass"
    ass.write_text(to_ass(timeline, "social").text)
    out = clip_dir / f"cap_out_{fps[0]}.mp4"
    render(timeline, clip, out, ass_path=ass)
    shown = _frames_with_text(out)
    assert shown[0] == cap.out_in_frame  # not one frame early, not one late
    assert shown[-1] + 1 == cap.out_out_frame
    assert shown == list(range(shown[0], shown[-1] + 1))  # no gaps


def test_a_hidden_caption_is_not_burned_in(clip_dir: Path) -> None:
    timeline = _captioned((30, 1))
    hidden = timeline.captions[0].model_copy(
        update={"status": "hidden", "out_in_frame": None, "out_out_frame": None}
    )
    timeline = timeline.model_copy(update={"captions": [hidden]})
    clip = media.make_black_clip(clip_dir / "black_hidden.mp4", frames=240, fps=(30, 1))
    ass = clip_dir / "hidden.ass"
    ass.write_text(to_ass(timeline, "social").text)
    out = clip_dir / "hidden_out.mp4"
    render(timeline, clip, out, ass_path=ass)
    assert _frames_with_text(out) == []


def test_a_path_with_spaces_colons_and_quotes_still_burns_in(clip_dir: Path) -> None:
    timeline = _captioned((30, 1))
    clip = media.make_black_clip(clip_dir / "black_odd.mp4", frames=240, fps=(30, 1))
    odd = clip_dir / "odd dir: it's [1],2"
    odd.mkdir()
    ass = odd / "c a:p.ass"
    ass.write_text(to_ass(timeline, "podcast").text)
    out = clip_dir / "odd_out.mp4"
    render(timeline, clip, out, ass_path=ass)
    assert _frames_with_text(out)


# ---------- an auto caption and a manual caption at the same moment (ADR-0016) ----------
def _two_at_once(both: bool) -> Timeline:
    timeline = _captioned((30, 1))
    manual = timeline.captions[0]
    auto = manual.model_copy(update={"caption_id": "cap_0002", "kind": "auto_caption"})
    return timeline.model_copy(update={"captions": [manual, auto] if both else [manual]})


def _rows_with_text(path: Path, frame: int) -> int:
    done = subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-an", "-pix_fmt", "gray",
         "-f", "rawvideo", "-"],
        capture_output=True, check=True, timeout=120,
    )  # fmt: skip
    image = done.stdout[frame * 160 * 120 : (frame + 1) * 160 * 120]
    return sum(1 for row in range(120) if max(image[row * 160 : (row + 1) * 160]) > 200)


def test_an_auto_and_a_manual_caption_at_once_are_both_written() -> None:
    timeline = _two_at_once(both=True)
    ass = to_ass(timeline, "social").text
    events = [line for line in ass.splitlines() if line.startswith("Dialogue:")]
    assert len(events) == 2
    assert "\\pos" not in ass  # no fixed position: libass stacks events that would collide
    assert to_srt(timeline).count(" --> ") == 2


def test_an_auto_and_a_manual_caption_at_once_are_stacked_not_drawn_over_each_other(
    clip_dir: Path,
) -> None:
    rows = []
    for both in (False, True):
        timeline = _two_at_once(both)
        clip = media.make_black_clip(clip_dir / "black_two.mp4", frames=240, fps=(30, 1))
        ass = clip_dir / f"two_{both}.ass"
        ass.write_text(to_ass(timeline, "social").text)
        out = clip_dir / f"two_out_{both}.mp4"
        render(timeline, clip, out, ass_path=ass)
        rows.append(_rows_with_text(out, timeline.captions[0].out_in_frame or 0))
    one, two = rows
    assert one > 0
    assert two >= 2 * one  # two lines of text, one above the other
