"""Sync check (M5): ffprobe on the finished file, against the timeline it was made from.

A render passes when its video has the timeline's frame count and its audio has the same
length and starts with the picture, each within 1 frame. Anything more is RENDER_SYNC_FAILED.
"""

from fractions import Fraction
from pathlib import Path

import pytest

from app.engine.models import Duration, Timeline
from app.media.errors import MediaError
from app.media.render import render
from app.media.sync_check import LIMIT_FRAMES, SyncReport, check, count_video_frames, measure
from tests.fixtures import media
from tests.fixtures.timelines import plain_timeline

NTSC = (30000, 1001)
FRAMES = 240


def _claims(timeline: Timeline, frames: int) -> Timeline:
    """The same timeline, but saying the render should be `frames` long."""
    return timeline.model_copy(update={"duration": Duration(out_frames=frames, ms=0)})


@pytest.fixture(scope="module")
def good(clip_dir: Path) -> tuple[Path, Timeline]:
    clip = media.make_beep_flash_clip(clip_dir / "sc_src.mp4", seconds=8, fps=NTSC)
    timeline = plain_timeline(FRAMES, NTSC)
    out = clip_dir / "sc_out.mp4"
    render(timeline, clip, out)
    return out, timeline


def test_the_limit_is_one_frame() -> None:
    assert LIMIT_FRAMES == 1


def test_a_good_render_passes_and_reports_what_it_measured(good: tuple[Path, Timeline]) -> None:
    out, timeline = good
    report = check(out, timeline)
    assert isinstance(report, SyncReport)
    assert report.expected_frames == FRAMES
    assert report.video_frames == FRAMES
    assert report.video_length_diff_frames == 0
    assert report.audio_length_diff_frames is not None
    assert abs(report.audio_length_diff_frames) <= 1
    assert report.av_offset_frames is not None
    assert abs(report.av_offset_frames) <= 1
    assert report.length_diff_frames <= 1


def test_video_exactly_one_frame_off_passes(good: tuple[Path, Timeline]) -> None:
    out, timeline = good
    for claimed in (FRAMES + 1, FRAMES - 1):
        report = check(out, _claims(timeline, claimed))
        assert abs(report.video_length_diff_frames) == 1


def test_video_two_frames_off_fails_with_render_sync_failed(good: tuple[Path, Timeline]) -> None:
    out, timeline = good
    for claimed in (FRAMES + 2, FRAMES - 2):
        with pytest.raises(MediaError) as caught:
            check(out, _claims(timeline, claimed))
        assert caught.value.code == "RENDER_SYNC_FAILED"
        assert caught.value.retryable is False


def test_offset_over_one_frame_fails(clip_dir: Path) -> None:
    late = media.make_late_audio_clip(clip_dir / "sc_late.mp4")  # audio starts 0.5 s late
    frames = count_video_frames(late)
    timeline = plain_timeline(frames, NTSC)
    report = measure(late, timeline)
    assert report.av_offset_frames is not None
    assert report.av_offset_frames > 10  # about 15 frames
    with pytest.raises(MediaError) as caught:
        check(late, timeline)
    assert caught.value.code == "RENDER_SYNC_FAILED"


def test_audio_that_leads_the_picture_also_fails(clip_dir: Path) -> None:
    early = media.make_early_audio_clip(clip_dir / "sc_early.mp4")  # picture starts 0.5 s late
    timeline = plain_timeline(count_video_frames(early), NTSC)
    report = measure(early, timeline)
    assert report.av_offset_frames is not None
    assert report.av_offset_frames < -10
    with pytest.raises(MediaError):
        check(early, timeline)


def test_audio_a_whole_second_short_fails(good: tuple[Path, Timeline], clip_dir: Path) -> None:
    out, timeline = good
    with pytest.raises(MediaError):
        check(out, _claims(timeline, FRAMES + 30))  # video and audio both a second short


def test_a_video_only_render_has_no_audio_numbers(clip_dir: Path) -> None:
    clip = media.make_beep_flash_clip(clip_dir / "sc_silent_src.mp4", seconds=8, with_audio=False)
    timeline = plain_timeline(FRAMES, NTSC)
    timeline = timeline.model_copy(
        update={"source": timeline.source.model_copy(update={"has_audio": False})}
    )
    out = clip_dir / "sc_silent_out.mp4"
    render(timeline, clip, out)
    report = check(out, timeline)
    assert report.av_offset_frames is None
    assert report.audio_length_diff_frames is None


def test_the_message_is_a_fixed_template_without_paths(
    clip_dir: Path, good: tuple[Path, Timeline]
) -> None:
    out, timeline = good
    with pytest.raises(MediaError) as caught:
        check(out, _claims(timeline, FRAMES + 5))
    assert str(clip_dir) not in str(caught.value)
    assert "frames" in caught.value.message


def test_the_report_gives_plain_numbers_for_the_manifest(good: tuple[Path, Timeline]) -> None:
    out, timeline = good
    numbers = check(out, timeline).as_manifest()
    assert set(numbers) == {
        "ok", "limit_frames", "expected_frames", "video_frames", "video_length_diff_frames",
        "audio_length_diff_frames", "length_diff_frames", "av_offset_frames",
    }  # fmt: skip
    assert numbers["ok"] is True
    assert isinstance(numbers["av_offset_frames"], float)
    assert Fraction(str(numbers["length_diff_frames"])) >= 0
