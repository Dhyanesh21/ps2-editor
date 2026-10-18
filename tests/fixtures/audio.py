"""Measure rendered audio with the standard library only."""

import math
import subprocess
from array import array
from pathlib import Path

SR = 16_000


def decode_mono(path: Path) -> array:  # type: ignore[type-arg]
    done = subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-vn", "-ac", "1", "-ar", str(SR),
         "-f", "s16le", "-"],
        capture_output=True, check=True, timeout=120,
    )  # fmt: skip
    samples = array("h")
    samples.frombytes(done.stdout)
    return samples


def tone_db(samples: array, freq: int, t0: float, t1: float) -> float:  # type: ignore[type-arg]
    """Level (dBFS, peak) of one frequency between t0 and t1 seconds (Goertzel)."""
    seg = samples[int(t0 * SR) : int(t1 * SR)]
    n = len(seg)
    if n == 0:
        return -120.0
    coeff = 2 * math.cos(2 * math.pi * freq / SR)
    s1 = s2 = 0.0
    for x in seg:
        s1, s2 = x + coeff * s1 - s2, s1
    power = s1 * s1 + s2 * s2 - coeff * s1 * s2
    amplitude = 2 * math.sqrt(max(power, 0.0)) / n
    return 20 * math.log10(amplitude / 32768) if amplitude > 0 else -120.0
