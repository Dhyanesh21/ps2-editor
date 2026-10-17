"""Check a Timeline against schemas/timeline.schema.json, the contract the renderer will read."""

import json
from pathlib import Path

from jsonschema import Draft202012Validator

from app.engine.models import Timeline

_SCHEMA = json.loads(
    (Path(__file__).parents[2] / "schemas" / "timeline.schema.json").read_text(encoding="utf-8")
)
_VALIDATOR = Draft202012Validator(_SCHEMA)


def assert_valid_timeline(timeline: Timeline) -> None:
    """Raise with every schema error listed if the dumped timeline breaks the contract."""
    errors = sorted(
        _VALIDATOR.iter_errors(timeline.model_dump(mode="json")), key=lambda e: list(e.path)
    )
    assert not errors, "\n".join(f"{list(e.path)}: {e.message}" for e in errors)
