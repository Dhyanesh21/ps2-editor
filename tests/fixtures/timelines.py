"""A minimal one-segment Timeline for tests that care about audio, not about edits."""

from collections.abc import Sequence

from app.engine.models import (
    AudioEffect,
    Duration,
    Music,
    Rational,
    Segment,
    Source,
    Timeline,
)


def plain_timeline(
    frames: int,
    fps: tuple[int, int] = (30, 1),
    *,
    audio_effects: Sequence[AudioEffect] = (),
    music: Sequence[Music] = (),
) -> Timeline:
    return Timeline(
        schema_version="1.0",
        source=Source(
            source_id="src_test",
            sha256="b" * 64,
            duration_ms=frames * 1000 * fps[1] // fps[0],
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
                src_out_ms=frames * 1000 * fps[1] // fps[0],
                src_in_frame=0,
                src_out_frame=frames,
                speed=Rational(num=1, den=1),
                out_in_frame=0,
                out_out_frame=frames,
            )
        ],
        captions=[],
        audio_effects=list(audio_effects),
        music=list(music),
        applied_groups=[],
        duration=Duration(out_frames=frames, ms=frames * 1000 * fps[1] // fps[0]),
        warnings=[],
    )
