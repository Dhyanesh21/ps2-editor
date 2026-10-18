"""Bleep and mute (M2): replace or silence the sound under a word's OUTPUT frames.

The spans come from `AudioEffect.out_spans`, which are final output frame numbers; nothing here
rounds them. They go into ffmpeg expressions as exact integer ratios (`(60*1001/30000)`), and
the gain is evaluated by ffmpeg on small blocks of samples (`asetnsamples`), so a span starts
and stops within about a millisecond of its frame, far inside the one-frame limit.

Both effects work on the audio AFTER the concat, so the frames are output frames.
"""

from fractions import Fraction

from app.engine.models import Timeline

BLEEP_HZ = 1000
BLEEP_LEVEL = "0.25"  # peak, as a fraction of full scale
RAMP = Fraction(5, 1000)  # 5 ms fade in and out of every span, so nothing clicks
WORK_RATE = 48_000  # the audio rate the effects and music stage works at
BLOCK = 32  # samples per audio frame in that stage: 32 / 48000 s is under 1 ms

Span = tuple[int, int]  # output frames [in, out)


def expr_seconds(frame: int, fps: Fraction) -> str:
    """A frame's start time as an ffmpeg expression: an exact integer ratio, never a float."""
    return f"({frame}*{fps.denominator}/{fps.numerator})"


def effect_spans(timeline: Timeline) -> tuple[list[Span], list[Span]]:
    """(mute spans, bleep spans) in output frames. An effect whose words were cut has none."""
    mutes: list[Span] = []
    bleeps: list[Span] = []
    for effect in timeline.audio_effects:
        target = mutes if effect.kind == "mute" else bleeps
        target += [(s.out_in_frame, s.out_out_frame) for s in effect.out_spans]
    return sorted(mutes), sorted(bleeps)


def _ramp_gate(span: Span, fps: Fraction) -> str:
    """0 outside the span, 1 inside, rising and falling over RAMP just inside its two edges."""
    start, end = expr_seconds(span[0], fps), expr_seconds(span[1], fps)
    ramp = f"{RAMP.numerator}/{RAMP.denominator}"
    return f"clip(min((t-{start})/({ramp}),({end}-t)/({ramp})),0,1)"


def mute_filters(spans: list[Span], fps: Fraction) -> list[str]:
    """One `volume` filter per span that takes the speech to zero inside it.

    Run after `asetnsamples=n=BLOCK` so the gain is re-evaluated every ~0.7 ms.
    """
    start_end = [(expr_seconds(a, fps), expr_seconds(b, fps)) for a, b in spans]
    return [
        f"volume=eval=frame:enable='between(t,{s},{e})':volume='1-{_ramp_gate(span, fps)}'"
        for span, (s, e) in zip(spans, start_end, strict=True)
    ]


def bleep_source(spans: list[Span], fps: Fraction, duration: int | str) -> str | None:
    """A mono audio source: a 1 kHz tone as long as the video, audible only inside the spans.

    `aevalsrc` evaluates per sample, so the tone starts on the sample, not on an audio frame.
    `duration` is seconds (already written as a decimal).
    """
    if not spans:
        return None
    gate = _ramp_gate(spans[0], fps)
    for span in spans[1:]:
        gate = f"max({gate},{_ramp_gate(span, fps)})"
    return f"aevalsrc='sin(2*PI*{BLEEP_HZ}*t)*{BLEEP_LEVEL}*{gate}':s={WORK_RATE}:d={duration}"
