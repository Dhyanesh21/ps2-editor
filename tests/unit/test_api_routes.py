"""The v1 routes (I2, I3, I7): TestClient with fakes for the database, queue, store and models.

Nothing here needs a key, Redis, Postgres or ffmpeg. The routes are thin on purpose, so most of
these tests are about the contract the form checks: what a POST answers, which statuses a job
shows, and which links appear once it has succeeded.
"""

import ast
import json
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.api import deps
from app.api.errors import WARNING_CODES
from app.api.main import app
from app.api.settings import ApiSettings
from app.api.storage_deps import require_store
from app.db import Job, Video, init_db, make_engine
from app.engine.models import Timeline
from app.jobs.callbacks import CallbackSettings
from app.jobs.instructions import InstructionSettings, run_instruction_job
from app.jobs.render import output_key
from app.storage import get_store
from app.storage.memory import InMemoryObjectStore
from app.storage.sources import source_key
from tests.fixtures.api import (
    CALLBACK_KEY,
    TOKEN,
    FakeQueue,
    FakeRedis,
    ReadyStore,
    mock_deps,
    seed_ready_video,
)

V1 = "/api/v1"
VIDEO_BYTES = b"not a real video: the upload route never opens it"


@dataclass
class Api:
    client: TestClient
    sessions: sessionmaker[Session]
    store: InMemoryObjectStore
    queue: FakeQueue
    redis: FakeRedis
    probe_store: ReadyStore


def make_api(engine: Engine) -> Iterator[Api]:
    """The api fixture's body, for any engine, so a test can have the same API on a file database."""
    init_db(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)
    store = InMemoryObjectStore()
    queue = FakeQueue()
    queue.instruction_hook = lambda job_id, session_id, instruction, **_: run_instruction_job(
        job_id,
        session_id=session_id,
        instruction=instruction,
        sessions=sessions,
        deps=mock_deps(),
        queue=queue,
    )  # the worker, here: runs each instruction job the moment it is queued
    redis = FakeRedis()
    probe_store = ReadyStore()
    app.dependency_overrides[deps.get_sessions] = lambda: sessions
    app.dependency_overrides[deps.get_queue] = lambda: queue
    app.dependency_overrides[deps.get_api_settings] = lambda: ApiSettings(
        max_upload_bytes=1000, api_token=SecretStr(TOKEN), rate_limit_requests=1000
    )
    app.dependency_overrides[deps.get_instruction_settings] = lambda: InstructionSettings()
    app.dependency_overrides[deps.get_rate_store] = lambda: redis
    app.dependency_overrides[deps.get_ready_redis] = lambda: redis
    app.dependency_overrides[get_store] = lambda: probe_store
    app.dependency_overrides[deps.get_callback_settings] = lambda: CallbackSettings(
        callback_hmac_key=SecretStr(CALLBACK_KEY)
    )
    app.dependency_overrides[require_store] = lambda: store
    client = TestClient(app, headers={"Authorization": f"Bearer {TOKEN}"})
    yield Api(client, sessions, store, queue, redis, probe_store)
    app.dependency_overrides.clear()


@pytest.fixture
def api() -> Iterator[Api]:
    yield from make_api(make_engine("sqlite://"))


def ready_video(api: Api) -> str:
    return seed_ready_video(api.sessions)


def start_session(api: Api) -> str:
    response = api.client.post(f"{V1}/sessions", json={"video_id": ready_video(api)})
    assert response.status_code == 201, response.text
    return str(response.json()["session_id"])


def error_of(response: Any) -> dict[str, Any]:
    error: dict[str, Any] = response.json()["error"]
    return error


# --- the shape of the API -------------------------------------------------------------------


def documented_routes() -> set[tuple[str, str]]:
    """(METHOD, path) of every route, read from the OpenAPI document the service publishes."""
    paths: dict[str, dict[str, Any]] = app.openapi()["paths"]
    return {(method.upper(), path) for path, item in paths.items() for method in item}


def test_every_route_but_the_probes_lives_under_api_v1() -> None:
    probes = {"/health", "/ready"}

    stray = {
        path
        for _, path in documented_routes()
        if path not in probes and not path.startswith(f"{V1}/")
    }

    assert stray == set()


def test_the_seven_routes_of_the_brief_exist() -> None:
    wanted = {
        ("POST", f"{V1}/videos"),
        ("GET", f"{V1}/jobs/{{job_id}}"),
        ("POST", f"{V1}/sessions"),
        ("POST", f"{V1}/sessions/{{session_id}}/instructions"),
        ("GET", f"{V1}/sessions/{{session_id}}/timeline"),
        ("GET", f"{V1}/sessions/{{session_id}}/history"),
        ("POST", f"{V1}/sessions/{{session_id}}/render"),
    }

    assert wanted <= documented_routes()


def test_the_routes_import_none_of_the_engine_logic() -> None:
    """Thin routes: they call app.jobs, which calls the engine. Only two engine names are
    imported, both as types (`Deps` for the dependency, `History` for the response), plus models."""
    source = (Path(__file__).parents[2] / "app" / "api" / "v1.py").read_text()
    engine_imports = {
        (node.module or "", alias.name)
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("app.engine")
        for alias in node.names
    }
    allowed_types = {("app.engine.apply", "Deps"), ("app.engine.history", "History")}

    leftover = {
        (module, name)
        for module, name in engine_imports
        if (module, name) not in allowed_types and module != "app.engine.models"
    }

    assert leftover == set()


# --- POST /videos ---------------------------------------------------------------------------


def test_an_upload_answers_202_with_a_job_and_queues_intake(api: Api) -> None:
    response = api.client.post(
        f"{V1}/videos", files={"file": ("talk.mp4", VIDEO_BYTES, "video/mp4")}
    )

    assert response.status_code == 202
    body = response.json()
    assert body["status"] == "queued"
    assert response.headers["location"] == f"{V1}/jobs/{body['job_id']}"
    [(func, args, _)] = api.queue.calls
    assert func.__name__ == "intake_job" and args == (body["job_id"],)


def test_the_uploaded_original_waits_unchanged_and_nothing_is_written_to_storage_yet(
    api: Api, upload_spool: Path
) -> None:
    """I3: the slow S3 write is the intake job's first stage, not the request's (ADR-0010).
    The job storing these bytes unchanged is tests/unit/test_intake_job.py (M1)."""
    import hashlib

    response = api.client.post(
        f"{V1}/videos", files={"file": ("talk.mp4", VIDEO_BYTES, "video/mp4")}
    )

    sha = hashlib.sha256(VIDEO_BYTES).hexdigest()
    assert response.status_code == 202
    assert api.store.put_count == 0 and not api.store.exists(source_key(sha))
    assert (upload_spool / sha).read_bytes() == VIDEO_BYTES  # M1: the exact bytes wait


def test_a_refused_copy_of_a_waiting_upload_does_not_take_its_file_away(
    api: Api, upload_spool: Path
) -> None:
    """Two uploads of the same bytes: the first waits for its job; the second is refused (bad
    callback). The refusal removes only its own copy (ADR-0010)."""
    import hashlib

    first = api.client.post(f"{V1}/videos", files={"file": ("a.mp4", VIDEO_BYTES, "video/mp4")})
    refused = api.client.post(
        f"{V1}/videos",
        files={"file": ("a.mp4", VIDEO_BYTES, "video/mp4")},
        data={"callback_url": "ftp://not-http.example/x"},
    )

    sha = hashlib.sha256(VIDEO_BYTES).hexdigest()
    assert (first.status_code, refused.status_code) == (202, 422)
    assert [p.name for p in upload_spool.iterdir()] == [sha]  # the waiting one, nothing else


def test_uploading_the_same_ready_video_again_is_already_succeeded(api: Api) -> None:
    import hashlib

    sha = hashlib.sha256(VIDEO_BYTES).hexdigest()
    seed_ready_video(api.sessions, sha=sha)

    response = api.client.post(
        f"{V1}/videos", files={"file": ("talk.mp4", VIDEO_BYTES, "video/mp4")}
    )

    assert response.status_code == 202 and api.queue.calls == []
    job = api.client.get(f"{V1}/jobs/{response.json()['job_id']}").json()
    assert (job["status"], job["progress"]) == ("succeeded", 100)


def test_a_url_answers_202_and_queues_a_fetch_without_touching_the_network(api: Api) -> None:
    response = api.client.post(f"{V1}/videos", json={"url": "https://example.com/talk.mp4"})

    assert response.status_code == 202
    [(func, args, _)] = api.queue.calls
    assert func.__name__ == "fetch_job"
    assert args == (response.json()["job_id"], "https://example.com/talk.mp4")


def test_a_url_that_points_inward_is_refused_with_the_envelope(api: Api) -> None:
    response = api.client.post(f"{V1}/videos", json={"url": "http://169.254.169.254/latest"})

    assert response.status_code == 422
    assert error_of(response)["code"] == "URL_NOT_ALLOWED"
    assert api.queue.calls == []


def test_a_post_with_neither_a_file_nor_a_url_is_refused(api: Api) -> None:
    response = api.client.post(f"{V1}/videos", json={})

    assert response.status_code == 422
    assert error_of(response)["code"] == "VALIDATION_FAILED"


def test_a_post_with_both_a_file_and_a_url_is_refused(api: Api) -> None:
    response = api.client.post(
        f"{V1}/videos",
        files={"file": ("a.mp4", VIDEO_BYTES, "video/mp4")},
        data={"url": "https://example.com/a.mp4"},
    )

    assert response.status_code == 422
    assert error_of(response)["code"] == "VALIDATION_FAILED"


def test_empty_url_and_callback_form_fields_count_as_absent(api: Api) -> None:
    # The /docs form sends every box, empty ones too: -F 'url=' -F 'callback_url='.
    response = api.client.post(
        f"{V1}/videos",
        files={"file": ("a.mp4", VIDEO_BYTES, "video/mp4")},
        data={"url": "", "callback_url": ""},
    )

    assert response.status_code == 202
    [(func, _, _)] = api.queue.calls
    assert func.__name__ == "intake_job"


def test_an_empty_upload_is_refused(api: Api) -> None:
    response = api.client.post(f"{V1}/videos", files={"file": ("a.mp4", b"", "video/mp4")})

    assert response.status_code == 422
    assert error_of(response)["code"] == "VALIDATION_FAILED"


def test_an_upload_over_the_configured_limit_is_refused(api: Api) -> None:
    response = api.client.post(
        f"{V1}/videos", files={"file": ("big.mp4", b"x" * 1001, "video/mp4")}
    )

    assert response.status_code == 413
    assert error_of(response)["code"] == "PAYLOAD_TOO_LARGE"
    assert api.queue.calls == []


# --- GET /jobs/{id} -------------------------------------------------------------------------


def make_job(api: Api, **fields: Any) -> str:
    with api.sessions() as db:
        job = Job(id=fields.pop("id", "j1"), kind=fields.pop("kind", "intake"), **fields)
        db.add(job)
        db.commit()
        return job.id


@pytest.mark.parametrize(
    ("stored", "shown"),
    [("queued", "queued"), ("running", "running"), ("done", "succeeded"), ("failed", "failed")],
)
def test_the_stored_status_is_shown_with_the_form_s_four_words(
    api: Api, stored: str, shown: str
) -> None:
    make_job(api, status=stored, progress=40)

    body = api.client.get(f"{V1}/jobs/j1").json()

    assert body["status"] == shown
    assert body["job_id"] == "j1"
    with api.sessions() as db:  # the database keeps its own word
        job = db.get(Job, "j1")
        assert job is not None and job.status == stored


@pytest.mark.parametrize("progress", [0, 37, 100])
def test_progress_is_a_whole_number_from_0_to_100(api: Api, progress: int) -> None:
    make_job(api, status="running", progress=progress)

    assert api.client.get(f"{V1}/jobs/j1").json()["progress"] == progress


def test_a_failed_job_shows_its_code_and_whether_to_retry(api: Api) -> None:
    make_job(api, status="failed", error_code="STT_PROVIDER_UNAVAILABLE", retryable=True)

    body = api.client.get(f"{V1}/jobs/j1").json()

    assert body["error"]["code"] == "STT_PROVIDER_UNAVAILABLE"
    assert body["error"]["retryable"] is True
    assert body["links"] == {}


def test_a_job_that_has_not_succeeded_has_no_links_and_no_error(api: Api) -> None:
    make_job(api, kind="render", status="running", progress=50)
    api.store.put_bytes(output_key("j1", "output.mp4"), b"partial")  # even if a file exists

    body = api.client.get(f"{V1}/jobs/j1").json()

    assert body["links"] == {} and body["error"] is None


def test_a_succeeded_render_links_to_every_file_it_made(api: Api) -> None:
    make_job(api, kind="render", status="done", progress=100)
    for name in ("output.mp4", "captions.srt", "captions.vtt", "captions.ass", "manifest.json"):
        api.store.put_bytes(output_key("j1", name), b"x")

    links = api.client.get(f"{V1}/jobs/j1").json()["links"]

    assert links == {
        "output": f"memory://{output_key('j1', 'output.mp4')}",
        "captions_srt": f"memory://{output_key('j1', 'captions.srt')}",
        "captions_vtt": f"memory://{output_key('j1', 'captions.vtt')}",
        "captions_ass": f"memory://{output_key('j1', 'captions.ass')}",
        "manifest": f"memory://{output_key('j1', 'manifest.json')}",
    }  # no preview was made, so no preview link


def test_a_succeeded_intake_names_the_video_it_made(api: Api) -> None:
    video_id = ready_video(api)
    make_job(api, status="done", progress=100, video_id=video_id)

    body = api.client.get(f"{V1}/jobs/j1").json()

    assert body["video_id"] == video_id and body["links"] == {}


def test_an_unknown_job_is_not_found(api: Api) -> None:
    response = api.client.get(f"{V1}/jobs/missing")

    assert response.status_code == 404
    assert error_of(response)["code"] == "NOT_FOUND"


# --- sessions -------------------------------------------------------------------------------


def test_a_session_starts_on_a_ready_video(api: Api) -> None:
    video_id = ready_video(api)

    response = api.client.post(f"{V1}/sessions", json={"video_id": video_id})

    assert response.status_code == 201
    assert response.json()["video_id"] == video_id and response.json()["session_id"]


def test_a_session_comes_with_the_transcript_data_warnings(api: Api) -> None:
    """O1b/O1d: the whole scan is shown once, when the session starts; edits repeat only theirs.
    The seeded record is from before overlaps were kept, so it has none and still works."""
    response = api.client.post(f"{V1}/sessions", json={"video_id": ready_video(api)})

    assert response.status_code == 201
    found = response.json()["data_warnings"]
    assert isinstance(found, list)
    assert all(w["code"] in WARNING_CODES and w["word_ids"] for w in found)


def test_a_session_on_an_unknown_video_is_not_found(api: Api) -> None:
    response = api.client.post(f"{V1}/sessions", json={"video_id": "v_nope"})

    assert response.status_code == 404 and error_of(response)["code"] == "NOT_FOUND"


def test_a_session_on_a_video_still_processing_is_a_conflict(api: Api) -> None:
    video_id = ready_video(api)
    with api.sessions() as db:
        video = db.get(Video, video_id)
        assert video is not None
        video.status = "pending"
        db.commit()

    response = api.client.post(f"{V1}/sessions", json={"video_id": video_id})

    assert response.status_code == 409 and error_of(response)["code"] == "VIDEO_NOT_READY"


def test_two_instructions_change_the_timeline_and_the_history(api: Api) -> None:
    session_id = start_session(api)

    first = api.client.post(
        f"{V1}/sessions/{session_id}/instructions", json={"instruction": "Cut the first 10 seconds"}
    )
    second = api.client.post(
        f"{V1}/sessions/{session_id}/instructions", json={"instruction": "Make it 3x faster"}
    )

    assert first.status_code == second.status_code == 200
    assert first.json()["status"] == second.json()["status"] == "applied"
    assert first.json()["time_policy"] == "current_output"  # M7
    timeline = api.client.get(f"{V1}/sessions/{session_id}/timeline").json()
    assert timeline["applied_groups"] == ["g_0001", "g_0002"]
    assert Timeline.model_validate(timeline)  # the engine's own schema
    history = api.client.get(f"{V1}/sessions/{session_id}/history").json()
    assert [g["instruction"] for g in history["groups"]] == [
        "Cut the first 10 seconds",
        "Make it 3x faster",
    ]
    assert second.json()["timeline_hash"] != first.json()["timeline_hash"]


def test_a_rejected_instruction_is_a_200_answer_not_an_http_error(api: Api) -> None:
    session_id = start_session(api)

    response = api.client.post(
        f"{V1}/sessions/{session_id}/instructions",
        json={"instruction": "What is the weather today?"},
    )

    assert response.status_code == 200  # M3: rejected is an answer the user reads
    assert response.json()["status"] == "rejected" and response.json()["code"] == "NOT_AN_EDIT"


@pytest.mark.parametrize("body", [{}, {"instruction": ""}, {"instruction": "   "}])
def test_an_empty_instruction_is_refused(api: Api, body: dict[str, Any]) -> None:
    session_id = start_session(api)

    response = api.client.post(f"{V1}/sessions/{session_id}/instructions", json=body)

    assert response.status_code == 422


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("post", "/sessions/nope/instructions"),
        ("get", "/sessions/nope/timeline"),
        ("get", "/sessions/nope/history"),
        ("post", "/sessions/nope/render"),
    ],
)
def test_an_unknown_session_is_not_found_on_every_route(api: Api, method: str, path: str) -> None:
    body = {"instruction": "undo"} if path.endswith("instructions") else {}
    kwargs: dict[str, Any] = {"json": body} if method == "post" else {}

    response = getattr(api.client, method)(f"{V1}{path}", **kwargs)

    assert response.status_code == 404 and error_of(response)["code"] == "NOT_FOUND"


# --- POST /sessions/{id}/render -------------------------------------------------------------


def test_a_render_answers_202_and_queues_the_job_with_the_current_timeline(api: Api) -> None:
    session_id = start_session(api)
    api.client.post(
        f"{V1}/sessions/{session_id}/instructions", json={"instruction": "Cut the first 10 seconds"}
    )

    response = api.client.post(
        f"{V1}/sessions/{session_id}/render",
        json={"preset": "social", "source_licence": "own work", "source_consent": "agreed"},
    )

    assert response.status_code == 202
    job_id = response.json()["job_id"]
    assert response.headers["location"] == f"{V1}/jobs/{job_id}"
    [(func, args, _)] = api.queue.calls
    assert func.__name__ == "render_job" and args[0] == job_id
    queued = json.loads(args[1])
    assert queued["timeline"] == api.client.get(f"{V1}/sessions/{session_id}/timeline").json()
    assert queued["preset"] == "social"
    assert queued["rights"] == {"source_licence": "own work", "source_consent": "agreed"}
    assert api.client.get(f"{V1}/jobs/{job_id}").json()["status"] == "queued"


def test_a_render_with_no_body_uses_the_defaults(api: Api) -> None:
    session_id = start_session(api)

    response = api.client.post(f"{V1}/sessions/{session_id}/render")

    assert response.status_code == 202
    queued = json.loads(api.queue.calls[0][1][1])
    assert queued["preset"] == "podcast" and queued["preview_720p"] is False


def test_a_render_preset_must_be_one_we_have(api: Api) -> None:
    session_id = start_session(api)

    response = api.client.post(f"{V1}/sessions/{session_id}/render", json={"preset": "cinema"})

    assert response.status_code == 422 and api.queue.calls == []


# --- a typed "render" ----------------------------------------------------------------------
# The engine only says "Render requested."; the API is what starts the job.


def say(api: Api, session_id: str, instruction: str) -> Any:
    return api.client.post(
        f"{V1}/sessions/{session_id}/instructions", json={"instruction": instruction}
    )


def test_a_typed_render_queues_exactly_one_render_job_and_names_it(api: Api) -> None:
    session_id = start_session(api)
    say(api, session_id, "Cut the first 10 seconds")

    response = say(api, session_id, "render")

    assert response.status_code == 200  # still an Answer, not a 202
    body = response.json()
    assert (body["status"], body["action"], body["summary"]) == (
        "applied",
        "render",
        "Render requested.",
    )
    job_id = body["render_job_id"]
    assert response.headers["location"] == f"{V1}/jobs/{job_id}"
    [(func, args, _)] = api.queue.calls
    assert func.__name__ == "render_job" and args[0] == job_id
    queued = json.loads(args[1])
    assert queued["timeline"] == api.client.get(f"{V1}/sessions/{session_id}/timeline").json()
    assert queued["preset"] == "podcast" and queued["preview_720p"] is False
    assert api.client.get(f"{V1}/jobs/{job_id}").json()["kind"] == "render"


@pytest.mark.parametrize("phrase", ["render", "render it", "export"])
def test_every_way_of_saying_render_starts_a_job(api: Api, phrase: str) -> None:
    session_id = start_session(api)

    body = say(api, session_id, phrase).json()

    assert body["render_job_id"] and len(api.queue.calls) == 1


def test_rendering_twice_makes_two_jobs_and_changes_no_history(api: Api) -> None:
    session_id = start_session(api)
    say(api, session_id, "Cut the first 10 seconds")
    before = api.client.get(f"{V1}/sessions/{session_id}/history").json()

    first = say(api, session_id, "render").json()["render_job_id"]
    second = say(api, session_id, "render").json()["render_job_id"]

    assert first != second and len(api.queue.calls) == 2
    assert api.client.get(f"{V1}/sessions/{session_id}/history").json() == before


@pytest.mark.parametrize(
    ("instruction", "status"),
    [
        ("Cut the first 10 seconds", "applied"),
        ("Make it 3x faster", "applied"),
        ("undo", "applied"),
        ("What is the weather today?", "rejected"),
        ("Cut everything", "rejected"),
        ("Remove the part about pricing", "needs_clarification"),
    ],
)
def test_no_other_answer_queues_a_render(api: Api, instruction: str, status: str) -> None:
    session_id = start_session(api)
    if instruction == "undo":
        say(api, session_id, "Cut the first 10 seconds")

    response = say(api, session_id, instruction)

    assert response.json()["status"] == status
    assert response.json()["render_job_id"] is None
    assert "location" not in response.headers
    assert api.queue.calls == []


def test_the_dedicated_render_endpoint_still_works_next_to_it(api: Api) -> None:
    session_id = start_session(api)

    response = api.client.post(f"{V1}/sessions/{session_id}/render")

    assert response.status_code == 202 and response.json()["job_id"]
    assert [call[0].__name__ for call in api.queue.calls] == ["render_job"]
