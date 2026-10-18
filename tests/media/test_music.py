"""Music (M2): a seeded generator, and ducking under speech with sidechaincompress.

The Timeline's `music` is built by hand here; replay() builds the same entries (tests/unit/test_replay_effects.py).
"""

import hashlib
import random
import subprocess
import time
from array import array
from pathlib import Path

import pytest

from app.engine.models import (
    AnchorPlacement,
    Duck,
    Music,
    MusicAsset,
    WholeVideoPlacement,
    WordAnchor,
)
from app.media.music import (
    LOOP_SECONDS,
    SAMPLE_RATE,
    duck_filter,
    music_loop,
    write_music_wav,
)
from app.media.render import render
from tests.fixtures import media
from tests.fixtures.audio import SR, decode_mono, tone_db
from tests.fixtures.timelines import plain_timeline

FRAMES = 120  # 4 s at 30 fps
MUSIC_HZ = 500
SPEECH_HZ = 300


def _music(
    gain_db: float = 0.0,
    duck: Duck | None = None,
    placement: WholeVideoPlacement | AnchorPlacement | None = None,
) -> Music:
    return Music(
        music_id="mus_0001",
        group_id="g_0001",
        asset=MusicAsset(uri="x", sha256="c" * 64, licence="test", ai_generated=False),
        placement=placement or WholeVideoPlacement(whole_video=True),
        gain_db=gain_db,
        duck=duck or Duck(enabled=True, depth_db=-12.0, attack_ms=20, release_ms=300),
    )


# ---------- the seeded generator ----------
def test_the_same_seed_gives_identical_audio() -> None:
    assert music_loop(7) == music_loop(7)


def test_a_different_seed_gives_different_audio() -> None:
    assert music_loop(7) != music_loop(8)


def test_the_seed_must_be_passed_in() -> None:
    with pytest.raises(TypeError):
        music_loop()  # type: ignore[call-arg]


def test_the_generator_reads_neither_the_clock_nor_the_global_random_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    expected = music_loop(3)

    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("the generator touched global state")

    for name in ("random", "seed", "randint", "choice", "uniform", "shuffle", "getrandbits"):
        monkeypatch.setattr(random, name, forbidden)
    for name in ("time", "monotonic", "perf_counter", "time_ns"):
        monkeypatch.setattr(time, name, forbidden)
    assert music_loop(3) == expected


def test_a_loop_is_whole_seconds_of_16_bit_mono_and_not_silent() -> None:
    pcm = music_loop(11)
    assert len(pcm) == LOOP_SECONDS * SAMPLE_RATE * 2
    samples = array("h")
    samples.frombytes(pcm)
    assert max(abs(s) for s in samples) > 2000
    assert max(abs(s) for s in samples) < 20000  # leaves room for the speech


def test_the_loop_starts_and_ends_at_silence_so_it_repeats_without_a_click() -> None:
    samples = array("h")
    samples.frombytes(music_loop(11))
    # every sound is faded to zero at its edge, so the seam between two repeats has no jump
    assert max(abs(s) for s in samples[:2]) < 100
    assert max(abs(s) for s in samples[-2:]) < 100


def test_the_wav_is_the_same_bytes_for_the_same_seed_and_longer_than_one_loop(
    tmp_path: Path,
) -> None:
    n = LOOP_SECONDS * SAMPLE_RATE * 2 + 12345
    sha_a = write_music_wav(tmp_path / "a.wav", 5, n)
    sha_b = write_music_wav(tmp_path / "b.wav", 5, n)
    sha_c = write_music_wav(tmp_path / "c.wav", 6, n)
    assert sha_a == sha_b != sha_c
    assert sha_a == hashlib.sha256((tmp_path / "a.wav").read_bytes()).hexdigest()
    assert (tmp_path / "a.wav").read_bytes() == (tmp_path / "b.wav").read_bytes()
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=sample_rate,channels,duration",
         "-of", "csv=p=0", str(tmp_path / "a.wav")],
        capture_output=True, text=True, check=True,
    )  # fmt: skip
    rate, channels, duration = probe.stdout.strip().split(",")
    assert (int(rate), int(channels)) == (SAMPLE_RATE, 1)
    assert abs(float(duration) - n / SAMPLE_RATE) < 0.001


# ---------- ducking, the fragment on its own ----------
def _duck_measure(depth_db: float) -> tuple[float, float, float]:
    """(music level while speech plays, music level well after, music level alone)."""
    duck = Duck(enabled=True, depth_db=depth_db, attack_ms=20, release_ms=300)
    graph = (
        f"aevalsrc='sin(2*PI*{MUSIC_HZ}*t)*0.25':s=48000:d=4[m];"
        f"aevalsrc='sin(2*PI*{SPEECH_HZ}*t)*0.125*lt(t,2)':s=48000:d=4[s];"
        f"[m][s]{duck_filter(duck)}[o]"
    )
    done = subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-filter_complex", graph, "-map", "[o]",
         "-ac", "1", "-ar", str(SR), "-f", "s16le", "-"],
        capture_output=True, check=True, timeout=60,
    )  # fmt: skip
    samples = array("h")
    samples.frombytes(done.stdout)
    return (
        tone_db(samples, MUSIC_HZ, 0.8, 1.8),
        tone_db(samples, MUSIC_HZ, 3.0, 3.8),
        tone_db(samples, MUSIC_HZ, 3.0, 3.8) - 0,
    )


@pytest.mark.parametrize("depth", [-6.0, -12.0, -18.0])
def test_music_drops_by_about_the_asked_depth_while_speech_plays_and_recovers(
    depth: float,
) -> None:
    during, after, _ = _duck_measure(depth)
    assert abs((during - after) - depth) <= 1.5
    assert abs(after - (-12.0)) <= 1.0  # 0.25 peak = -12 dBFS: back to full level


def test_the_duck_filter_uses_the_given_attack_and_release() -> None:
    text = duck_filter(Duck(enabled=True, depth_db=-12, attack_ms=35, release_ms=450))
    assert text.startswith("sidechaincompress=")
    assert "attack=35" in text and "release=450" in text


# ---------- in a render ----------
@pytest.fixture(scope="module")
def speech_then_silence(clip_dir: Path) -> Path:
    return media.make_tone_clip(
        clip_dir / "speech2s.mp4",
        frames=FRAMES,
        freq=SPEECH_HZ,
        amplitude="0.125",
        speech_seconds=2,
    )


@pytest.fixture(scope="module")
def music_wav(clip_dir: Path) -> Path:
    return media.make_tone_wav(clip_dir / "m500.wav", freq=MUSIC_HZ, seconds=6)


def _render_with_music(
    clip_dir: Path, clip: Path, wav: Path, name: str, music: Music, **kwargs: object
) -> array:  # type: ignore[type-arg]
    out = clip_dir / f"{name}.mp4"
    render(
        plain_timeline(FRAMES, music=[music]),
        clip,
        out,
        music_files={"mus_0001": wav},
        **kwargs,  # type: ignore[arg-type]
    )
    return decode_mono(out)


def test_music_plays_at_its_gain_and_the_speech_is_still_there(
    clip_dir: Path, speech_then_silence: Path, music_wav: Path
) -> None:
    off = Duck(enabled=False, depth_db=0.0)
    out = _render_with_music(clip_dir, speech_then_silence, music_wav, "m_gain", _music(-6.0, off))
    assert abs(tone_db(out, MUSIC_HZ, 3.0, 3.8) - (-12.0 - 6.0)) <= 1.5
    assert abs(tone_db(out, SPEECH_HZ, 0.5, 1.8) - (-18.0)) <= 1.5


def test_music_is_ducked_under_speech_in_a_render_and_comes_back(
    clip_dir: Path, speech_then_silence: Path, music_wav: Path
) -> None:
    duck = Duck(enabled=True, depth_db=-12.0, attack_ms=20, release_ms=300)
    ducked = _render_with_music(
        clip_dir, speech_then_silence, music_wav, "m_duck", _music(0.0, duck)
    )
    off = Duck(enabled=False, depth_db=0.0)
    plain = _render_with_music(
        clip_dir, speech_then_silence, music_wav, "m_noduck", _music(0.0, off)
    )
    drop = tone_db(plain, MUSIC_HZ, 0.8, 1.8) - tone_db(ducked, MUSIC_HZ, 0.8, 1.8)
    assert abs(drop - 12.0) <= 2.0
    assert abs(tone_db(ducked, MUSIC_HZ, 3.0, 3.8) - tone_db(plain, MUSIC_HZ, 3.0, 3.8)) <= 1.0
    assert abs(tone_db(ducked, SPEECH_HZ, 0.5, 1.8) - tone_db(plain, SPEECH_HZ, 0.5, 1.8)) <= 1.0


def test_generated_music_renders_and_the_seed_decides_the_sound(
    clip_dir: Path, speech_then_silence: Path
) -> None:
    n = 5 * SAMPLE_RATE
    levels = []
    for seed in (1, 1, 2):
        wav = clip_dir / f"gen_{seed}.wav"
        write_music_wav(wav, seed, n)
        out = _render_with_music(
            clip_dir, speech_then_silence, wav, f"gen_out_{seed}", _music(-6.0)
        )
        levels.append(out)
    window = slice(int(3.0 * SR), int(3.8 * SR))
    assert max(abs(s) for s in levels[0][window]) > 300  # audible in the silent half
    # two renders of the same seed carry the same music; a different seed does not
    assert levels[0][window] != levels[2][window]
    diff_same = max(abs(a - b) for a, b in zip(levels[0][window], levels[1][window], strict=True))
    diff_other = max(abs(a - b) for a, b in zip(levels[0][window], levels[2][window], strict=True))
    assert diff_same < diff_other


def test_anchor_music_needs_its_output_frames_from_the_caller(
    clip_dir: Path, speech_then_silence: Path, music_wav: Path
) -> None:
    anchor = AnchorPlacement(anchor=WordAnchor(first_word="w_0001", last_word="w_0002"))
    with pytest.raises(ValueError, match="anchor"):
        _render_with_music(
            clip_dir, speech_then_silence, music_wav, "m_anchor_bad", _music(0.0, placement=anchor)
        )


def test_anchor_music_is_only_audible_inside_its_span(
    clip_dir: Path, speech_then_silence: Path, music_wav: Path
) -> None:
    anchor = AnchorPlacement(anchor=WordAnchor(first_word="w_0001", last_word="w_0002"))
    off = Duck(enabled=False, depth_db=0.0)
    out = _render_with_music(
        clip_dir, speech_then_silence, music_wav, "m_anchor",
        _music(0.0, off, placement=anchor), music_spans={"mus_0001": (60, 90)},
    )  # fmt: skip
    assert abs(tone_db(out, MUSIC_HZ, 2.1, 2.9) - (-12.0)) <= 1.5
    assert tone_db(out, MUSIC_HZ, 0.5, 1.8) < -50
    assert tone_db(out, MUSIC_HZ, 3.15, 3.9) < -50
