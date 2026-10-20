"""The schema sent to Groq with strict:true must obey Groq's rules (console.groq.com/docs/structured-outputs):
every property required, additionalProperties false on every object, optional = nullable, anyOf
only. Keywords the docs do not list as supported are removed."""

from typing import Any

from pydantic import BaseModel

from app.engine.models import Intent, ParseResult
from app.parser.llm import strict_schema

FORBIDDEN = {"oneOf", "discriminator", "minItems", "maxItems", "default", "format", "pattern"}


def _walk(node: Any) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    if isinstance(node, dict):
        found.append(node)
        for value in node.values():
            found.extend(_walk(value))
    elif isinstance(node, list):
        for value in node:
            found.extend(_walk(value))
    return found


def _objects(schema: dict[str, Any]) -> list[dict[str, Any]]:
    return [n for n in _walk(schema) if n.get("type") == "object"]


def test_every_object_is_closed_and_fully_required() -> None:
    schema = strict_schema(ParseResult)
    objects = _objects(schema)
    assert len(objects) >= 8  # ParseResult, Intent, Style and the seven targets
    for obj in objects:
        assert obj["additionalProperties"] is False
        assert sorted(obj["required"]) == sorted(obj["properties"])


def test_no_keyword_outside_the_documented_set() -> None:
    schema = strict_schema(ParseResult)
    for node in _walk(schema):
        assert not FORBIDDEN & set(node), FORBIDDEN & set(node)


def test_optional_fields_are_nullable_not_missing() -> None:
    schema = strict_schema(Intent)
    factor = schema["properties"]["factor"]
    assert {"type": "null"} in factor["anyOf"]
    assert "factor" in schema["required"]


def test_the_target_union_is_one_flat_anyof_of_refs_and_null() -> None:
    schema = strict_schema(Intent)
    branches = schema["properties"]["target"]["anyOf"]
    assert (
        len([b for b in branches if "$ref" in b]) == 8
    )  # time, words, topic, caption_ref, edit_ref, music_ref, whole_video, vague
    assert {"type": "null"} in branches
    assert not any("anyOf" in b for b in branches)  # no union inside the union


def test_every_ref_resolves() -> None:
    schema = strict_schema(ParseResult)
    for node in _walk(schema):
        if "$ref" in node:
            name = node["$ref"].removeprefix("#/$defs/")
            assert name in schema["$defs"], node["$ref"]


def test_the_kind_tag_stays_a_constant() -> None:
    schema = strict_schema(ParseResult)
    time_target = schema["$defs"]["TimeTarget"]
    assert time_target["properties"]["kind"]["enum"] == ["time"]


def test_works_for_any_pydantic_model() -> None:
    class Small(BaseModel):
        a: int
        b: str | None = None

    schema = strict_schema(Small)
    assert schema["required"] == ["a", "b"]
    assert schema["additionalProperties"] is False


def test_a_valid_reply_still_validates_after_the_changes() -> None:
    reply = {
        "intents": [
            {
                "op": "cut",
                "target": {"kind": "time", "time_text": "the first 30 seconds"},
                "after": None,
                "keep": None,
                "factor": None,
                "factor_mode": None,
                "text": None,
                "style": None,
                "min_silence_s": None,
                "preset": None,
                "music_source": None,
                "reason": None,
                "role_speaker": None,
                "role": None,
            }
        ]
    }
    assert ParseResult.model_validate(reply).intents[0].op == "cut"
    assert set(reply["intents"][0]) == set(strict_schema(Intent)["required"])


def test_no_anyof_has_two_branches_of_the_same_primitive_type() -> None:
    """Groq strict mode refuses a union whose branches share a primitive type: live 2026-10-20,
    HTTP 400 duplicate_primitive_types on TopicTarget.speaker (two string enums, host/guest and
    speaker_N), which made every parse fail as PROVIDER_UNAVAILABLE. One enum per field."""
    schema = strict_schema(ParseResult)
    for node in _walk(schema):
        if "anyOf" not in node:
            continue
        kinds = [b["type"] for b in node["anyOf"] if isinstance(b, dict) and "type" in b]
        assert len(kinds) == len(set(kinds)), node


def test_no_nullable_field_is_a_one_value_enum() -> None:
    """Groq strict mode accepts the schema but then fails its OWN check of a correct answer when a
    nullable field is an enum of one value: live 2026-10-20, TopicTarget.scope ["all"] | null made
    every topic parse (even "Remove the part about pricing") a 400 json_validate_failed. With two
    values it passes. A one-value enum that is not nullable (the `kind` tags) is fine."""
    schema = strict_schema(ParseResult)
    for node in _walk(schema):
        branches = node.get("anyOf") or []
        if not any(b == {"type": "null"} for b in branches):
            continue
        for branch in branches:
            assert len(branch.get("enum", [None, None])) != 1, node
