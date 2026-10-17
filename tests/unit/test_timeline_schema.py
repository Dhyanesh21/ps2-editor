"""Task 1.1: Timeline models match schemas/timeline.schema.json and round-trip through JSON."""

import json
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator
from pydantic import ValidationError

from app.engine.models import Timeline

SCHEMA = json.loads(
    (Path(__file__).parents[2] / "schemas" / "timeline.schema.json").read_text(encoding="utf-8")
)
SHA = "a" * 64

# Worked-example shape at 30000/1001 fps, written exactly as the model should dump it:
# optional fields are absent, required-but-nullable fields keep their null.
SAMPLE: dict[str, Any] = {
    "schema_version": "1.0",
    "source": {
        "source_id": "src_1",
        "sha256": SHA,
        "duration_ms": 300000,
        "fps": {"num": 30000, "den": 1001},
        "width": 1920,
        "height": 1080,
        "has_audio": True,
        "vfr_normalised": False,
    },
    "transcript_sha256": SHA,
    "time_policy": "current_output",
    "segments": [
        {
            "seg_id": "seg_0001",
            "src_in_ms": 30000,
            "src_out_ms": 90000,
            "src_in_frame": 899,
            "src_out_frame": 2698,
            "speed": {"num": 1, "den": 1},
            "out_in_frame": 0,
            "out_out_frame": 1799,
        },
        {
            "seg_id": "seg_0002",
            "src_in_ms": 90000,
            "src_out_ms": 120000,
            "src_in_frame": 2698,
            "src_out_frame": 3597,
            "speed": {"num": 2, "den": 1},
            "out_in_frame": 1799,
            "out_out_frame": 2249,
        },
    ],
    "captions": [
        {
            "caption_id": "cap_0001",
            "group_id": "g_0001",
            "kind": "caption",
            "anchor": {"first_word": "w_0118", "last_word": "w_0121"},
            "text": "Welcome!",
            "style": {"color": "red", "size": "m"},
            "status": "shown",
            "out_in_frame": 360,
            "out_out_frame": 432,
            "min_display_extended": False,
        },
        {
            "caption_id": "cap_0002",
            "group_id": "g_0001",
            "kind": "caption",
            "anchor": {"first_word": "w_0001", "last_word": "w_0002"},
            "text": "Hidden",
            "style": {},
            "status": "hidden",
            "out_in_frame": None,
            "out_out_frame": None,
            "min_display_extended": False,
        },
    ],
    "audio_effects": [
        {
            "effect_id": "fx_1",
            "group_id": "g_0005",
            "kind": "bleep",
            "anchor": {"first_word": "w_0402", "last_word": "w_0402"},
            "out_spans": [{"out_in_frame": 900, "out_out_frame": 915}],
            "low_confidence": False,
        }
    ],
    "music": [
        {
            "music_id": "mus_1",
            "group_id": "g_0010",
            "asset": {"uri": "assets/m.wav", "sha256": SHA, "licence": "CC0", "ai_generated": True},
            "placement": {"whole_video": True},
            "gain_db": -18.0,
            "duck": {"enabled": True, "depth_db": -12.0, "attack_ms": 50},
        }
    ],
    "protected_ranges": [{"src_in_ms": 1000, "src_out_ms": 1500}],
    "applied_groups": ["g_0001", "g_0002"],
    "duration": {"out_frames": 2249, "ms": 75041},
    "warnings": [{"code": "SPEED_CLAMPED", "message": "x", "group_id": "g_0004"}],
}


def test_schema_itself_is_valid() -> None:
    Draft202012Validator.check_schema(SCHEMA)


def test_sample_is_valid_against_the_json_schema() -> None:
    Draft202012Validator(SCHEMA).validate(SAMPLE)


def test_model_dump_is_valid_against_the_json_schema() -> None:
    dumped = Timeline.model_validate(SAMPLE).model_dump(mode="json")
    Draft202012Validator(SCHEMA).validate(dumped)


def test_model_dump_equals_the_canonical_sample() -> None:
    assert Timeline.model_validate(SAMPLE).model_dump(mode="json") == SAMPLE


def test_timeline_round_trips_through_json() -> None:
    timeline = Timeline.model_validate(SAMPLE)
    assert Timeline.model_validate_json(timeline.model_dump_json()) == timeline


def _bad(path: list[str | int], value: Any) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(json.dumps(SAMPLE))
    node: Any = data
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = value
    return data


@pytest.mark.parametrize(
    "bad",
    [
        _bad(["segments", 0, "speed", "num"], 0),
        _bad(["segments", 0, "speed", "den"], 0),
        _bad(["applied_groups", 0], "group_1"),
        _bad(["captions", 0, "anchor", "first_word"], "word_1"),
        _bad(["transcript_sha256"], "XYZ"),
        _bad(["time_policy"], "original"),
        _bad(["schema_version"], "2.0"),
        _bad(["captions", 0, "text"], ""),
        _bad(["warnings", 0, "code"], "lowercase"),
        _bad(["source", "duration_ms"], 0),
        _bad(["music", 0, "gain_db"], 3.0),
    ],
)
def test_invalid_timelines_are_rejected_by_both(bad: dict[str, Any]) -> None:
    assert list(Draft202012Validator(SCHEMA).iter_errors(bad)), "schema should reject it"
    with pytest.raises(ValidationError):
        Timeline.model_validate(bad)


def test_unknown_field_is_rejected() -> None:
    with pytest.raises(ValidationError):
        Timeline.model_validate({**SAMPLE, "created_at": "2026-01-01"})
