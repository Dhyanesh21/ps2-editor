"""Canonical JSON and the timeline hash (C2). Pure: no I/O, clock or randomness."""

import hashlib
import json

from app.engine.models import Timeline


def canonical_json(timeline: Timeline) -> str:
    """Sorted keys, no spaces, non-ASCII kept as is.

    exclude_none=False is spelled out on purpose: optional schema properties are already omitted
    by the models (exclude_if), and required-but-nullable ones (a hidden caption's out frames)
    must stay as null. exclude_none=True would delete those required keys.
    """
    return json.dumps(
        timeline.model_dump(mode="json", exclude_none=False),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )


def timeline_hash(timeline: Timeline) -> str:
    return hashlib.sha256(canonical_json(timeline).encode("utf-8")).hexdigest()
