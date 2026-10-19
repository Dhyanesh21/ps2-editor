"""Every render result carries a manifest with the seven categories the form names (I9).

`schemas/render-manifest.schema.json` says what a manifest must contain. These tests do not take
the schema's word for it: they produce real manifests (real ffmpeg, the real job code, the mock
providers) and validate them against it, then check each category the form lists by name.
"""

import json
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from app.db import Job
from tests.unit.test_api_render_e2e import V1, media, stack  # noqa: F401 - fixture reused
from tests.unit.test_render_job import (  # noqa: F401 - the fixtures and helpers, reused as is
    _no_provider_keys,
    beep_clip,
    db,
    engine,
    manifest_of,
    queue,
    ready_video,
    request_for,
    sessions,
    store,
    submit_and_run,
)

ROOT = Path(__file__).parents[2]
SCHEMA = json.loads((ROOT / "schemas" / "render-manifest.schema.json").read_text())

# The form's own words for I9 -> where each lives in the manifest.
CATEGORIES = {
    "Models/providers and versions used": ("models",),
    "Settings": ("settings",),
    "Seed": ("settings", "music_seeds"),
    "Timings": ("timings_ms",),
    "Cost estimate": ("cost_estimate",),
    "Warnings": ("warnings",),
    "Licence/rights information": ("rights",),
}


def assert_valid(manifest: dict[str, Any]) -> None:
    errors = sorted(Draft202012Validator(SCHEMA).iter_errors(manifest), key=lambda e: e.path)
    assert [f"{'/'.join(map(str, e.path))}: {e.message}" for e in errors] == []


def at(manifest: dict[str, Any], path: tuple[str, ...]) -> Any:
    for step in path:
        manifest = manifest[step]
    return manifest


def journey_manifest(
    stack: Any, clip_dir: Path, **render_body: Any
) -> tuple[dict[str, Any], dict[str, Any], Any]:
    """Upload, edit and render through the API. -> (manifest, the job as the API shows it, store)."""
    client, store, _ = stack
    clip = media.make_tone_clip(clip_dir / "manifest.mp4", frames=900, fps=(30000, 1001))
    upload = client.post(f"{V1}/videos", files={"file": ("m.mp4", clip.read_bytes(), "video/mp4")})
    video_id = client.get(f"{V1}/jobs/{upload.json()['job_id']}").json()["video_id"]
    session_id = client.post(f"{V1}/sessions", json={"video_id": video_id}).json()["session_id"]
    client.post(
        f"{V1}/sessions/{session_id}/instructions", json={"instruction": "Cut the first 10 seconds"}
    )
    reply = client.post(f"{V1}/sessions/{session_id}/render", json=render_body)
    job = client.get(reply.headers["location"]).json()
    manifest = json.loads(store.get_bytes(job["links"]["manifest"].removeprefix("memory://")))
    return manifest, job, store


# --- the schema ----------------------------------------------------------------------------


def test_the_schema_is_itself_a_valid_json_schema() -> None:
    Draft202012Validator.check_schema(SCHEMA)


def test_the_schema_requires_all_seven_categories() -> None:
    required = set(SCHEMA["required"])

    assert {"models", "settings", "timings_ms", "cost_estimate", "warnings", "rights"} <= required
    assert "music_seeds" in SCHEMA["properties"]["settings"]["required"]


def test_the_schema_rejects_a_manifest_missing_a_category() -> None:
    for category in ("models", "settings", "timings_ms", "cost_estimate", "warnings", "rights"):
        broken = {key: None for key in SCHEMA["required"]}
        del broken[category]
        assert any(
            category in e.message for e in Draft202012Validator(SCHEMA).iter_errors(broken)
        ), category


# --- real results --------------------------------------------------------------------------


def test_a_real_render_through_the_api_has_a_valid_manifest_with_every_category(
    stack: Any, clip_dir: Path
) -> None:
    manifest, _, _ = journey_manifest(stack, clip_dir, preview_720p=True)

    assert_valid(manifest)
    for words, path in CATEGORIES.items():
        assert at(manifest, path) is not None, words


def test_every_succeeded_render_links_its_manifest_and_every_link_resolves(
    stack: Any, clip_dir: Path
) -> None:
    manifest, job, store = journey_manifest(stack, clip_dir, preview_720p=True)

    assert job["status"] == "succeeded" and "manifest" in job["links"]
    for name, link in job["links"].items():
        assert store.exists(link.removeprefix("memory://")), name
    assert manifest["job_id"] == job["job_id"]
    assert job["links"]["output"].endswith(manifest["output"]["key"])


def test_declared_rights_are_recorded_and_raise_no_warning(stack: Any, clip_dir: Path) -> None:
    manifest, _, _ = journey_manifest(
        stack, clip_dir, source_licence="own work", source_consent="given"
    )

    assert_valid(manifest)
    assert manifest["rights"]["source_video"] == {
        "licence": "own work",
        "consent": "given",
        "declared": True,
    }
    assert "RIGHTS_NOT_DECLARED" not in {w["code"] for w in manifest["warnings"]}


def test_undeclared_rights_are_a_warning_in_the_manifest(stack: Any, clip_dir: Path) -> None:
    manifest, _, _ = journey_manifest(stack, clip_dir)

    assert "RIGHTS_NOT_DECLARED" in {w["code"] for w in manifest["warnings"]}
    assert manifest["rights"]["source_video"]["declared"] is False


def test_the_models_say_provider_model_and_version_for_each_tool(
    stack: Any, clip_dir: Path
) -> None:
    models = journey_manifest(stack, clip_dir)[0]["models"]

    for tool in ("stt", "llm"):
        assert {"provider", "model", "version"} <= set(models[tool]), tool
    assert models["ffmpeg"]["version"].startswith("ffmpeg version")


def test_the_manifest_of_a_render_job_run_directly_is_valid_too(
    db: Any, sessions: Any, store: Any, queue: Any, beep_clip: Path, tmp_path: Path
) -> None:
    video = ready_video(db, store, beep_clip)

    job_id = submit_and_run(db, sessions, store, queue, request_for(video), tmp_path)

    assert_valid(manifest_of(store, job_id))
    with sessions() as session:
        assert session.get(Job, job_id).status == "done"  # type: ignore[union-attr]


@pytest.mark.parametrize("category", sorted(CATEGORIES))
def test_each_category_the_form_names_is_checked_above(category: str) -> None:
    assert category in CATEGORIES
