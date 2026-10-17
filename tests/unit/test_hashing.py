"""Task 1.1: the timeline hash is sha256 over canonical JSON (sorted keys, compact, UTF-8)."""

import copy
import hashlib
import json
import re
from typing import Any

import pytest

from app.engine.hashing import canonical_json, timeline_hash
from app.engine.models import Timeline
from tests.unit.test_timeline_schema import SAMPLE


def _timeline(data: dict[str, Any] | None = None) -> Timeline:
    return Timeline.model_validate(SAMPLE if data is None else data)


def _with(path: list[str | int], value: Any) -> dict[str, Any]:
    data = copy.deepcopy(SAMPLE)
    node: Any = data
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = value
    return data


def _reversed_keys(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _reversed_keys(value[key]) for key in reversed(list(value))}
    if isinstance(value, list):
        return [_reversed_keys(item) for item in value]
    return value


def test_hash_is_64_lowercase_hex() -> None:
    assert re.fullmatch(r"[0-9a-f]{64}", timeline_hash(_timeline()))


def test_hash_is_sha256_of_the_utf8_canonical_json() -> None:
    expected = json.dumps(SAMPLE, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    assert canonical_json(_timeline()) == expected
    assert timeline_hash(_timeline()) == hashlib.sha256(expected.encode("utf-8")).hexdigest()


def test_hash_is_identical_across_100_runs() -> None:
    hashes = {timeline_hash(_timeline()) for _ in range(100)}
    assert len(hashes) == 1


@pytest.mark.parametrize(
    "changed",
    [
        _with(["source", "fps", "den"], 1000),
        _with(["source", "has_audio"], False),
        _with(["transcript_sha256"], "b" * 64),
        _with(["segments", 0, "src_in_ms"], 30001),
        _with(["segments", 1, "speed", "num"], 3),
        _with(["captions", 0, "text"], "Welcome"),
        _with(["captions", 0, "style", "color"], "blue"),
        _with(["captions", 1, "out_in_frame"], 0),
        _with(["audio_effects", 0, "out_spans"], []),
        _with(["music", 0, "gain_db"], -17.0),
        _with(["music", 0, "duck", "attack_ms"], 51),
        _with(["protected_ranges"], []),
        _with(["applied_groups"], ["g_0002", "g_0001"]),
        _with(["duration", "ms"], 75042),
        _with(["warnings", 0, "message"], "y"),
    ],
)
def test_hash_changes_when_one_field_changes(changed: dict[str, Any]) -> None:
    assert timeline_hash(_timeline(changed)) != timeline_hash(_timeline())


def test_hash_ignores_the_key_order_of_the_input() -> None:
    assert timeline_hash(_timeline(_reversed_keys(SAMPLE))) == timeline_hash(_timeline())


def test_absent_and_explicit_null_optional_fields_hash_the_same() -> None:
    explicit = _with(["warnings", 0, "group_id"], None)
    absent = copy.deepcopy(SAMPLE)
    del absent["warnings"][0]["group_id"]
    assert timeline_hash(_timeline(explicit)) == timeline_hash(_timeline(absent))


def test_required_nullable_fields_stay_in_the_hash_as_null() -> None:
    assert '"out_in_frame":null' in canonical_json(_timeline())


def test_canonical_json_is_compact_and_sorted() -> None:
    text = canonical_json(_timeline())
    assert '": ' not in text
    assert '", ' not in text
    assert list(json.loads(text)) == sorted(json.loads(text))
    assert text == json.dumps(
        json.loads(text), sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )


def test_non_ascii_text_is_not_escaped() -> None:
    data = _with(["captions", 0, "text"], "Café — 你好")
    text = canonical_json(_timeline(data))
    assert "Café — 你好" in text
    assert "\\u" not in text
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    assert timeline_hash(_timeline(data)) == digest
