"""Music (M2): a seeded generator, and ducking under speech with sidechaincompress.

The generator is a pure function of its seed. It makes one short loop with its own
`random.Random(seed)` (never the module-level random functions, never the clock) and repeats it
to the length asked for, so the same seed always gives byte-identical audio and a different seed
gives a different tune. The caller passes the seed in, so it can be recorded in the manifest.

Ducking turns the music down while there is speech: the speech is the sidechain of a compressor
that works on the music. See `duck_filter` for how loud the dip really is.
"""

import hashlib
import math
import random
import struct
import wave
from pathlib import Path

from app.engine.models import Duck

SAMPLE_RATE = 48_000
LOOP_SECONDS = 8  # 4 bars of 2 s (120 bpm)
_BARS = 4
_BAR_SECONDS = LOOP_SECONDS // _BARS
_ARP_NOTES_PER_BAR = 8
_PEAK = 32767

# Ducking. sidechaincompress has no "depth in dB" setting: a compressor lowers the music by
# (speech level - threshold) * (1 - 1/ratio). With a high ratio and the threshold put
# `depth / (1 - 1/ratio)` dB under an assumed speech level, the dip comes out at about `depth`
# for speech near that level. Louder speech ducks a little more, quieter speech a little less.
DUCK_RATIO = 20
SPEECH_REF_DB = -18.0  # peak level of the speech the threshold is aimed at
_MIN_THRESHOLD = 0.000976563  # ffmpeg's lowest allowed threshold (-60 dB)
DEFAULT_ATTACK_MS = 20
DEFAULT_RELEASE_MS = 300


def _midi_hz(note: int) -> float:
    return 440.0 * 2 ** ((note - 69) / 12)


def _to_pcm16(samples: list[float]) -> bytes:
    """Little-endian 16-bit PCM. Half up by floor(x + 1/2); no Python round()."""
    ints = [max(-_PEAK, min(_PEAK, math.floor(x * _PEAK + 0.5))) for x in samples]
    return struct.pack(f"<{len(ints)}h", *ints)


def music_loop(seed: int) -> bytes:
    """One 8 s loop of 16-bit mono PCM at 48 kHz for `seed`.

    A minor or major pentatonic chord per bar (soft pad + bass) with an eighth-note arpeggio on
    top. Every sound fades to zero at its end, so the loop repeats without a click.
    """
    rng = random.Random(seed)
    root = rng.choice([45, 47, 48, 50, 52, 53, 55])
    scale = rng.choice([[0, 3, 5, 7, 10], [0, 2, 4, 7, 9]])
    total = LOOP_SECONDS * SAMPLE_RATE
    mix = [0.0] * total
    bar_len = _BAR_SECONDS * SAMPLE_RATE
    note_len = bar_len // _ARP_NOTES_PER_BAR
    release = SAMPLE_RATE * 5 // 1000

    for bar in range(_BARS):
        degrees = sorted(rng.sample(range(len(scale)), 3))
        chord = [root + 12 + scale[d] for d in degrees]
        arp = [rng.choice(chord) + 12 for _ in range(_ARP_NOTES_PER_BAR)]
        base = bar * bar_len

        for note in chord:  # pad: fundamental plus a quiet second harmonic, Hann window
            step = 2 * math.pi * _midi_hz(note) / SAMPLE_RATE
            for i in range(bar_len):
                window = 0.5 - 0.5 * math.cos(2 * math.pi * i / bar_len)
                phase = step * i
                mix[base + i] += 0.07 * window * (math.sin(phase) + 0.3 * math.sin(2 * phase))

        step = 2 * math.pi * _midi_hz(chord[0] - 12) / SAMPLE_RATE  # bass: root, one octave down
        for i in range(bar_len):
            window = 0.5 - 0.5 * math.cos(2 * math.pi * i / bar_len)
            mix[base + i] += 0.12 * window * math.sin(step * i)

        for n, note in enumerate(arp):  # arpeggio: plucked, 5 ms attack and release
            step = 2 * math.pi * _midi_hz(note) / SAMPLE_RATE
            start = base + n * note_len
            for i in range(note_len):
                envelope = math.exp(-6.0 * i / note_len)
                envelope *= min(1.0, i / release, (note_len - i) / release)
                mix[start + i] += 0.08 * envelope * math.sin(step * i)
    return _to_pcm16(mix)


def write_music_wav(path: Path, seed: int, duration_samples: int) -> str:
    """Write `duration_samples` of the seed's music as a mono WAV; return the file's sha256.

    The loop repeats and the last repeat is cut at the exact length. The bytes depend on
    (seed, duration_samples) only.
    """
    loop = music_loop(seed)
    wanted = duration_samples * 2
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(SAMPLE_RATE)
        written = 0
        while written < wanted:
            chunk = loop[: wanted - written]
            out.writeframes(chunk)
            written += len(chunk)
    return hashlib.sha256(path.read_bytes()).hexdigest()


def duck_filter(duck: Duck) -> str:
    """`sidechaincompress` for music (first input) keyed by speech (second input).

    The depth is approximate, as the module note says; the tests measure it within 1.5 dB for
    speech near SPEECH_REF_DB.
    """
    depth = abs(duck.depth_db)
    threshold_db = SPEECH_REF_DB - depth / (1 - 1 / DUCK_RATIO)
    threshold = max(10 ** (threshold_db / 20), _MIN_THRESHOLD)
    attack = DEFAULT_ATTACK_MS if duck.attack_ms is None else max(duck.attack_ms, 1)
    release = DEFAULT_RELEASE_MS if duck.release_ms is None else max(duck.release_ms, 1)
    return (
        f"sidechaincompress=threshold={threshold:.6f}:ratio={DUCK_RATIO}"
        f":attack={attack}:release={release}:makeup=1"
    )
