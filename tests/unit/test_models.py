"""Task 1.1: Intent / Operation models accept the brief's examples and reject anything else.

Coverage gaps noted for later (out of scope for this step):
- ParseResult max_length=5 is not tested.
- OpMusic, OpProtect and OpMute (mute variant) are not exercised by any example.
- src_ms must be exactly two items; nothing checks that yet.
"""

from typing import Any

import pytest
from pydantic import ValidationError

from app.engine.models import Anchor, EditGroup, Intent, OpCut, ParseResult, Provenance
from tests.fixtures.examples import EXAMPLES

GROUPS = [(text, group) for text, _, group in EXAMPLES if group is not None]


@pytest.mark.parametrize(("text", "parse"), [(t, p) for t, p, _ in EXAMPLES])
def test_example_intents_validate(text: str, parse: dict[str, Any]) -> None:
    assert ParseResult.model_validate(parse).intents


@pytest.mark.parametrize(("text", "group"), GROUPS)
def test_example_edit_groups_validate(text: str, group: dict[str, Any]) -> None:
    parsed = EditGroup.model_validate(group)
    assert parsed.enabled is True
    assert all(op.why.instruction for op in parsed.ops)


def test_unknown_field_is_rejected() -> None:
    with pytest.raises(ValidationError):
        Intent.model_validate({"op": "undo", "surprise": 1})


def test_unknown_target_kind_is_rejected() -> None:
    with pytest.raises(ValidationError):
        Intent.model_validate({"op": "cut", "target": {"kind": "vibes"}})


def test_parse_result_needs_at_least_one_intent() -> None:
    with pytest.raises(ValidationError):
        ParseResult.model_validate({"intents": []})


def test_every_operation_requires_why() -> None:
    with pytest.raises(ValidationError):
        OpCut.model_validate({"op": "cut", "src_ms": [0, 1000]})


def test_anchor_defaults_source_ref_to_main() -> None:
    assert Anchor(first_word="w_0001", last_word="w_0002").source_ref == "main"


def test_provenance_defaults_to_current_output_time_policy() -> None:
    assert Provenance(instruction="x").time_policy == "current_output"
