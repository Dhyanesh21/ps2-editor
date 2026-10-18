import shutil
from fractions import Fraction
from pathlib import Path

import pytest

from app.media.errors import MediaError
from app.media.probe import (
    audio_offset_ms,
    is_variable_frame_rate,
    parse_fraction,
    probe,
    seconds_to_ms,
)

FPS_2997 = Fraction(30000, 1001)


# --- pure helpers: no ffmpeg needed ------------------------------------------------------


def test_parse_fraction_keeps_the_exact_ratio() -> None:
    assert parse_fraction("30000/1001") == Fraction(30000, 1001)
    assert parse_fraction("25/1") == Fraction(25)


@pytest.mark.parametrize("bad", ["0/0", "", "abc", "30/0", "-5/1"])
def test_parse_fraction_rejects_unusable_rates(bad: str) -> None:
    with pytest.raises(ValueError):
        parse_fraction(bad)


def test_seconds_to_ms_rounds_half_up_once() -> None:
    assert seconds_to_ms("2.969633") == 2970
    assert seconds_to_ms("0.0005") == 1  # exactly half a millisecond goes up, not to even
    assert seconds_to_ms("0.0015") == 2
    assert seconds_to_ms("3") == 3000


def _times(frames: list[int], fps: int = 30) -> list[Fraction]:
    return [Fraction(f, fps) for f in frames]


def test_even_gaps_are_not_vfr() -> None:
    assert is_variable_frame_rate(_times(list(range(30))), Fraction(30)) is False


def test_one_dropped_frame_is_vfr() -> None:
    frames = [f for f in range(30) if f != 12]
    assert is_variable_frame_rate(_times(frames), Fraction(30)) is True


def test_packet_order_does_not_matter() -> None:
    # B-frames make ffprobe list packets out of order; the rule must sort first.
    shuffled = _times([0, 3, 1, 2, 6, 4, 5, 9, 7, 8])
    assert is_variable_frame_rate(shuffled, Fraction(30)) is False


def test_millisecond_rounding_noise_is_not_vfr() -> None:
    jittery = [Fraction((i * 1001 + 15) // 30, 1000) for i in range(60)]  # whole ms, half up
    assert is_variable_frame_rate(jittery, FPS_2997) is False


def test_fewer_than_two_frames_is_not_vfr() -> None:
    assert is_variable_frame_rate([], Fraction(30)) is False
    assert is_variable_frame_rate([Fraction(0)], Fraction(30)) is False


def test_audio_offset_is_audio_start_minus_video_start_in_ms() -> None:
    assert audio_offset_ms(Fraction("0.476009"), Fraction(0)) == 476
    assert audio_offset_ms(Fraction(0), Fraction("0.5")) == -500
    assert audio_offset_ms(Fraction("1.2"), Fraction("1.2")) == 0
    assert audio_offset_ms(Fraction("0.0005"), Fraction(0)) == 1  # half up


# --- real ffprobe ------------------------------------------------------------------------


def test_probe_reads_a_constant_rate_clip(av_clip: Path) -> None:
    result = probe(av_clip)

    assert result.fps == FPS_2997
    assert isinstance(result.fps, Fraction)
    assert isinstance(result.duration_ms, int)
    assert abs(result.duration_ms - 3000) <= 34  # within one frame
    assert (result.width, result.height) == (320, 240)
    assert result.has_audio is True
    assert result.is_vfr is False


def test_probe_sees_a_video_without_audio(silent_video_clip: Path) -> None:
    result = probe(silent_video_clip)

    assert result.has_audio is False
    assert result.is_vfr is False


def test_probe_flags_variable_frame_rate(vfr_clip: Path) -> None:
    result = probe(vfr_clip)

    assert result.is_vfr is True
    assert result.fps == Fraction(30)  # the container still claims a flat 30


def test_garbage_file_is_unreadable_media(not_media: Path) -> None:
    with pytest.raises(MediaError) as caught:
        probe(not_media)

    assert caught.value.code == "UNREADABLE_MEDIA"
    assert caught.value.retryable is False
    assert caught.value.message


def test_missing_file_is_unreadable_media(tmp_path: Path, ffmpeg_required: None) -> None:
    with pytest.raises(MediaError) as caught:
        probe(tmp_path / "nope.mp4")

    assert caught.value.code == "UNREADABLE_MEDIA"


def test_a_file_name_starting_with_a_dash_is_not_an_option(av_clip: Path, tmp_path: Path) -> None:
    odd = tmp_path / "-version.mp4"
    shutil.copy(av_clip, odd)

    assert probe(odd).fps == FPS_2997


def test_missing_ffprobe_is_a_retryable_tool_failure(
    av_clip: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", "")

    with pytest.raises(MediaError) as caught:
        probe(av_clip)

    assert caught.value.code == "MEDIA_TOOL_FAILED"
    assert caught.value.retryable is True


def test_probe_reports_audio_that_starts_late(late_audio_clip: Path) -> None:
    assert 400 <= probe(late_audio_clip).audio_offset_ms <= 550


def test_probe_reports_audio_that_starts_early(early_audio_clip: Path) -> None:
    assert -550 <= probe(early_audio_clip).audio_offset_ms <= -450


def test_probe_reports_no_offset_for_normal_clips(av_clip: Path, silent_video_clip: Path) -> None:
    assert abs(probe(av_clip).audio_offset_ms) < 34  # less than one frame
    assert probe(silent_video_clip).audio_offset_ms == 0
