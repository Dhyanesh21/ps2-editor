import hashlib
import wave
from fractions import Fraction
from pathlib import Path

import pytest

from app.media.config import MediaSettings
from app.media.errors import MediaError
from app.media.normalise import (
    SilenceSpan,
    alignment_filter,
    make_cfr_copy,
    needs_alignment,
    normalise,
    parse_silencedetect,
    snap_fps,
    wav_duration_ms,
)
from app.media.probe import probe

LOG = """\
[silencedetect @ 0x55] silence_start: 1.000021
[silencedetect @ 0x55] silence_end: 2.000045 | silence_duration: 1.000024
"""


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# --- pure helpers: no ffmpeg needed ------------------------------------------------------


@pytest.mark.parametrize(
    ("reported", "expected"),
    [
        (Fraction(30000, 1001), Fraction(30000, 1001)),
        (Fraction(2997, 100), Fraction(30000, 1001)),
        (Fraction(24), Fraction(24)),
        (Fraction(2398, 100), Fraction(24000, 1001)),
        (Fraction(25), Fraction(25)),
        (Fraction(600), Fraction(60)),  # some phone files report 600 or 90000 here
        (Fraction(90000), Fraction(60)),
    ],
)
def test_snap_fps_lands_on_a_standard_rate(reported: Fraction, expected: Fraction) -> None:
    assert snap_fps(reported) == expected


def test_parse_silencedetect_gives_whole_milliseconds() -> None:
    assert parse_silencedetect(LOG, total_ms=3000) == [SilenceSpan(1000, 2000)]


def test_parse_silencedetect_rounds_half_up() -> None:
    log = "silence_start: 1.0005\nsilence_end: 2.0015 | silence_duration: 1.001\n"

    assert parse_silencedetect(log, total_ms=3000) == [SilenceSpan(1001, 2002)]


def test_a_silence_still_open_at_the_end_is_closed_at_the_file_length() -> None:
    assert parse_silencedetect("silence_start: 2.5\n", total_ms=3000) == [SilenceSpan(2500, 3000)]


def test_a_slightly_negative_start_is_clamped_to_zero() -> None:
    log = "silence_start: -0.000021\nsilence_end: 0.5 | silence_duration: 0.5\n"

    assert parse_silencedetect(log, total_ms=3000) == [SilenceSpan(0, 500)]


def test_no_silence_lines_means_no_spans() -> None:
    assert parse_silencedetect("size=N/A time=00:00:03\n", total_ms=3000) == []


def test_settings_defaults_and_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    defaults = MediaSettings()
    assert (defaults.silence_noise_db, defaults.silence_min_ms) == (-30, 300)

    monkeypatch.setenv("SILENCE_NOISE_DB", "-40")
    monkeypatch.setenv("SILENCE_MIN_MS", "500")
    assert (MediaSettings().silence_noise_db, MediaSettings().silence_min_ms) == (-40, 500)


def test_alignment_filter_pads_late_audio_and_trims_early_audio() -> None:
    assert alignment_filter(476) == "adelay=476:all=1"
    assert alignment_filter(-500) == "atrim=start=0.500,asetpts=PTS-STARTPTS"
    assert alignment_filter(-1250) == "atrim=start=1.250,asetpts=PTS-STARTPTS"
    assert alignment_filter(0) is None


def test_offsets_under_one_frame_are_not_aligned() -> None:
    fps = Fraction(30000, 1001)  # one frame is 33.37 ms
    assert needs_alignment(33, fps) is False
    assert needs_alignment(-33, fps) is False
    assert needs_alignment(34, fps) is True
    assert needs_alignment(-500, fps) is True


# --- real ffmpeg -------------------------------------------------------------------------


def test_no_audio_fails_clearly(silent_video_clip: Path, tmp_path: Path) -> None:
    with pytest.raises(MediaError) as caught:
        normalise(silent_video_clip, tmp_path)

    assert caught.value.code == "NO_AUDIO_TRACK"
    assert caught.value.retryable is False
    assert caught.value.message


def test_garbage_input_is_unreadable_media(not_media: Path, tmp_path: Path) -> None:
    with pytest.raises(MediaError) as caught:
        normalise(not_media, tmp_path)

    assert caught.value.code == "UNREADABLE_MEDIA"


def test_constant_rate_clip_gets_no_copy_and_no_warning(av_clip: Path, tmp_path: Path) -> None:
    result = normalise(av_clip, tmp_path)

    assert result.working_video == av_clip
    assert result.warnings == ()
    assert result.probe.is_vfr is False


def test_vfr_clip_gets_a_constant_rate_working_copy(vfr_clip: Path, tmp_path: Path) -> None:
    result = normalise(vfr_clip, tmp_path)

    assert result.working_video != vfr_clip
    assert result.working_video.parent == tmp_path
    assert result.warnings == ("VFR_NORMALISED",)
    fixed = probe(result.working_video)
    assert fixed.is_vfr is False
    assert fixed.fps == Fraction(30)
    assert abs(fixed.duration_ms - result.probe.duration_ms) <= 67  # within two frames


def test_wav_is_16khz_mono(av_clip: Path, tmp_path: Path) -> None:
    result = normalise(av_clip, tmp_path)

    with wave.open(str(result.wav_path)) as wav:
        assert (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) == (16000, 1, 2)


def test_silence_between_the_two_tones_is_found(av_clip: Path, tmp_path: Path) -> None:
    result = normalise(av_clip, tmp_path)

    assert len(result.silences) == 1
    span = result.silences[0]
    assert abs(span.start_ms - 1000) <= 100
    assert abs(span.end_ms - 2000) <= 100


def test_settings_change_what_counts_as_silence(av_clip: Path, tmp_path: Path) -> None:
    strict = MediaSettings(silence_min_ms=1500)  # the gap is only ~1000 ms long

    assert normalise(av_clip, tmp_path, strict).silences == ()


def test_the_original_file_is_never_modified(av_clip: Path, vfr_clip: Path, tmp_path: Path) -> None:
    before = {p: sha256(p) for p in (av_clip, vfr_clip)}

    normalise(av_clip, tmp_path / "a")
    normalise(vfr_clip, tmp_path / "b")

    assert {p: sha256(p) for p in (av_clip, vfr_clip)} == before


def test_cfr_copy_refuses_to_write_over_its_input(vfr_clip: Path, tmp_path: Path) -> None:
    original = tmp_path / "original.mp4"
    original.write_bytes(vfr_clip.read_bytes())
    alias = tmp_path / "alias.mp4"
    alias.symlink_to(original)
    before = sha256(original)

    for dest in (original, alias):  # the same path, and a different name for the same file
        with pytest.raises(ValueError, match="original"):
            make_cfr_copy(original, dest, Fraction(30))

    assert sha256(original) == before


def test_missing_ffmpeg_is_a_retryable_tool_failure(
    vfr_clip: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", "")

    with pytest.raises(MediaError) as caught:
        make_cfr_copy(vfr_clip, tmp_path / "out.mp4", Fraction(30))

    assert caught.value.code == "MEDIA_TOOL_FAILED"
    assert caught.value.retryable is True


def test_late_audio_silence_is_reported_on_the_video_clock(
    late_audio_clip: Path, tmp_path: Path
) -> None:
    result = normalise(late_audio_clip, tmp_path)

    assert "AUDIO_OFFSET_ALIGNED" in result.warnings
    # Before the audio starts there is nothing to hear, so a span from 0 is correct too.
    assert result.silences[0].start_ms == 0
    gap = [s for s in result.silences if s.start_ms > 1000]
    assert len(gap) == 1
    assert abs(gap[0].start_ms - 1500) <= 100  # tone gap, 0.5 s later than in the audio
    assert abs(gap[0].end_ms - 2500) <= 100


def test_early_audio_is_trimmed_to_start_at_the_first_video_frame(
    early_audio_clip: Path, tmp_path: Path
) -> None:
    result = normalise(early_audio_clip, tmp_path)

    assert "AUDIO_OFFSET_ALIGNED" in result.warnings
    # 3.0 s of audio minus the 0.5 s that played before the first frame.
    assert abs(wav_duration_ms(result.wav_path) - 2500) <= 100


def test_a_normal_clip_is_not_realigned(av_clip: Path, tmp_path: Path) -> None:
    result = normalise(av_clip, tmp_path)

    assert "AUDIO_OFFSET_ALIGNED" not in result.warnings
    assert abs(result.silences[0].start_ms - 1000) <= 100  # unchanged from before


def test_vfr_copy_and_audio_offset_stay_on_one_clock(
    vfr_late_audio_clip: Path, tmp_path: Path
) -> None:
    result = normalise(vfr_late_audio_clip, tmp_path)

    copy = probe(result.working_video)
    aligned = abs(copy.audio_offset_ms) >= 34
    expected = 3000 + (copy.audio_offset_ms if aligned else 0)
    assert abs(wav_duration_ms(result.wav_path) - expected) <= 150
    assert ("AUDIO_OFFSET_ALIGNED" in result.warnings) is aligned


def test_a_missing_encoder_is_a_clear_tool_failure(
    vfr_clip: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = tmp_path / "bin" / "ffmpeg"
    fake.parent.mkdir()
    fake.write_text(
        '#!/bin/sh\nfor a in "$@"; do\n'
        '  if [ "$a" = "-encoders" ]; then echo " A....D aac    AAC"; exit 0; fi\n'
        "done\nexit 1\n"
    )
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", str(fake.parent))

    with pytest.raises(MediaError) as caught:
        make_cfr_copy(vfr_clip, tmp_path / "out.mp4", Fraction(30))

    assert caught.value.code == "MEDIA_TOOL_FAILED"
    assert "libx264" in caught.value.message
    assert caught.value.retryable is True
