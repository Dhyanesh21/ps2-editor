"""openapi.yaml is the contract (I2), and it must match the running service exactly.

The committed file is compared, byte for byte, with what the app generates now, so any route,
field or error that changes without `make openapi` fails here. A matching file is not enough: it
must also tell the truth, so real responses are validated against the schemas it declares, and
what the service does but FastAPI cannot see by itself (the Idempotency-Key header, the upload
body, our error envelope on 401, 422 and 429) is checked to be declared.
"""

import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient
from jsonschema import validate
from pydantic import SecretStr

from app.api import deps
from app.api.main import app
from app.api.openapi import render_openapi
from app.api.settings import ApiSettings
from app.db import Job
from app.jobs.instructions import InstructionSettings
from tests.fixtures.api import TOKEN
from tests.unit.test_api_routes import V1, VIDEO_BYTES, Api, api, start_session  # noqa: F401

ROOT = Path(__file__).parents[2]
FILE = ROOT / "openapi.yaml"
PROBES = {"/health", "/ready"}
METHODS = {"get", "post", "put", "patch", "delete"}


def document() -> dict[str, Any]:
    loaded: dict[str, Any] = yaml.safe_load(FILE.read_text())
    return loaded


def operations(doc: dict[str, Any]) -> list[tuple[str, str, dict[str, Any]]]:
    return [
        (path, method, operation)
        for path, item in doc["paths"].items()
        for method, operation in item.items()
        if method in METHODS
    ]


def v1_operations() -> list[tuple[str, str, dict[str, Any]]]:
    return [op for op in operations(document()) if op[0].startswith(f"{V1}/")]


# --- the file is the service ----------------------------------------------------------------


def test_the_committed_file_is_exactly_what_the_app_generates_now() -> None:
    assert FILE.exists(), "run `make openapi` and commit openapi.yaml"

    assert FILE.read_text() == render_openapi(app), "the API changed: run `make openapi`"


def test_generating_twice_gives_the_same_text() -> None:
    assert render_openapi(app) == render_openapi(app)


def test_the_running_service_serves_the_same_document_as_the_file() -> None:
    served = TestClient(app).get("/openapi.json").json()

    assert served == document()


def test_it_is_openapi_3_1() -> None:
    assert str(document()["openapi"]).startswith("3.1")


def test_every_route_but_the_probes_is_under_api_v1() -> None:
    stray = [p for p in document()["paths"] if p not in PROBES and not p.startswith(f"{V1}/")]

    assert stray == []
    assert PROBES <= set(document()["paths"])


def test_the_export_script_writes_the_same_text(tmp_path: Path) -> None:
    out = tmp_path / "out.yaml"

    subprocess.run(
        [sys.executable, "scripts/export_openapi.py", "--out", str(out)],
        cwd=ROOT,
        check=True,
        capture_output=True,
        timeout=60,
    )

    assert out.read_text() == render_openapi(app)


# --- it tells the truth about what the service does -----------------------------------------


def test_every_post_declares_the_idempotency_key_header() -> None:
    posts = [op for op in v1_operations() if op[1] == "post"]

    assert len(posts) >= 4  # videos, sessions, instructions, render
    for path, _, operation in posts:
        header = [p for p in operation.get("parameters", []) if p["name"] == "Idempotency-Key"]
        assert len(header) == 1, path
        assert header[0]["in"] == "header" and header[0].get("required", False) is False
        assert header[0]["schema"]["type"] == "string"


def test_the_upload_route_declares_both_ways_in_and_the_callback() -> None:
    body = document()["paths"][f"{V1}/videos"]["post"]["requestBody"]["content"]

    multipart = body["multipart/form-data"]["schema"]["properties"]
    plain = body["application/json"]["schema"]["properties"]
    assert multipart["file"] == {"type": "string", "format": "binary"}
    assert {"url", "callback_url"} <= set(multipart) and {"url", "callback_url"} <= set(plain)


def test_the_render_body_declares_the_callback_url() -> None:
    schemas = document()["components"]["schemas"]

    assert "callback_url" in schemas["RenderBody"]["properties"]


@pytest.mark.parametrize("status", ["401", "422", "429"])
def test_every_v1_operation_declares_the_error_envelope_for(status: str) -> None:
    for path, method, operation in v1_operations():
        schema = operation["responses"][status]["content"]["application/json"]["schema"]
        assert schema == {"$ref": "#/components/schemas/ErrorResponse"}, f"{method} {path}"


def test_our_422_is_the_envelope_and_the_frameworks_default_is_gone() -> None:
    text = FILE.read_text()

    assert "HTTPValidationError" not in text and "ValidationError" not in text
    assert set(document()["components"]["schemas"]["ErrorResponse"]["required"]) == {"error"}


def test_the_bearer_scheme_is_on_every_v1_operation_and_on_no_probe() -> None:
    doc = document()

    for path, _, operation in operations(doc):
        assert bool(operation.get("security")) == path.startswith(f"{V1}/"), path


# --- which routes run as jobs (I3) -----------------------------------------------------------

# Every route that starts background work can answer 202 with a job_id; every other route answers
# inline. This pins the split the audit describes. The instruction route is a job that the route
# waits for (up to INSTRUCTION_WAIT_S): 200 with the answer if it ended in time, else 202.
RUNS_AS_A_JOB = {
    ("post", f"{V1}/videos"),
    ("post", f"{V1}/sessions/{{session_id}}/render"),
    ("post", f"{V1}/sessions/{{session_id}}/instructions"),
}
ANSWERS_INLINE = {
    ("get", f"{V1}/jobs/{{job_id}}"),
    ("post", f"{V1}/sessions"),
    ("get", f"{V1}/sessions/{{session_id}}/timeline"),
    ("get", f"{V1}/sessions/{{session_id}}/history"),
}
INSTRUCTIONS = f"{V1}/sessions/{{session_id}}/instructions"


def test_the_instruction_route_declares_both_of_its_answers() -> None:
    responses = document()["paths"][INSTRUCTIONS]["post"]["responses"]

    ok = responses["200"]["content"]["application/json"]["schema"]
    accepted = responses["202"]["content"]["application/json"]["schema"]
    assert ok == {"$ref": "#/components/schemas/InstructionAnswer"}
    assert accepted == {"$ref": "#/components/schemas/JobAccepted"}
    assert "Location" in responses["202"]["headers"]


def test_the_instruction_body_declares_the_optional_callback_url() -> None:
    schema = document()["components"]["schemas"]["InstructionBody"]

    assert "callback_url" in schema["properties"] and "callback_url" not in schema["required"]


def test_the_job_view_declares_the_result_an_instruction_job_ends_with() -> None:
    properties = document()["components"]["schemas"]["JobView"]["properties"]

    assert "result" in properties


def test_the_routes_that_answer_202_are_exactly_the_ones_that_start_a_job() -> None:
    accepted = {(m, p) for p, m, op in v1_operations() if "202" in op["responses"]}

    assert accepted == RUNS_AS_A_JOB


def test_every_other_v1_route_answers_inline_and_none_is_unclassified() -> None:
    everything = {(m, p) for p, m, _ in v1_operations()}

    assert everything == RUNS_AS_A_JOB | ANSWERS_INLINE


# --- real answers match what the file declares ----------------------------------------------


def conforms(doc: dict[str, Any], path: str, method: str, status: int, body: Any) -> None:
    declared = doc["paths"][path][method]["responses"][str(status)]
    schema = declared["content"]["application/json"]["schema"]
    validate(body, {**schema, "components": doc["components"]})


def test_a_job_that_does_not_exist_answers_as_declared(api: Api) -> None:
    response = api.client.get(f"{V1}/jobs/none")

    assert response.status_code == 404
    # 404 is not declared per route; it is the envelope like every other error
    validate(
        response.json(),
        {"$ref": "#/components/schemas/ErrorResponse", "components": document()["components"]},
    )


def test_a_refused_token_answers_as_declared(api: Api) -> None:
    response = TestClient(app).get(f"{V1}/jobs/x")

    assert response.status_code == 401
    conforms(document(), f"{V1}/jobs/{{job_id}}", "get", 401, response.json())


def test_an_invalid_request_answers_as_declared(api: Api) -> None:
    response = api.client.post(f"{V1}/sessions", json={})

    assert response.status_code == 422
    conforms(document(), f"{V1}/sessions", "post", 422, response.json())


def test_a_limited_caller_answers_as_declared(api: Api) -> None:
    app.dependency_overrides[deps.get_api_settings] = lambda: ApiSettings(
        api_token=SecretStr(TOKEN), rate_limit_requests=1
    )
    api.client.get(f"{V1}/jobs/x")

    response = api.client.get(f"{V1}/jobs/x")

    assert response.status_code == 429
    conforms(document(), f"{V1}/jobs/{{job_id}}", "get", 429, response.json())


def test_an_accepted_upload_answers_as_declared(api: Api) -> None:
    response = api.client.post(f"{V1}/videos", json={"url": "https://example.com/a.mp4"})

    assert response.status_code == 202
    conforms(document(), f"{V1}/videos", "post", 202, response.json())


def test_a_job_view_answers_as_declared(api: Api) -> None:
    job_id = api.client.post(f"{V1}/videos", json={"url": "https://example.com/a.mp4"}).json()[
        "job_id"
    ]

    response = api.client.get(f"{V1}/jobs/{job_id}")

    assert response.status_code == 200
    conforms(document(), f"{V1}/jobs/{{job_id}}", "get", 200, response.json())


def test_a_quick_instruction_answers_as_declared(api: Api) -> None:
    session_id = start_session(api)

    response = api.client.post(
        f"{V1}/sessions/{session_id}/instructions", json={"instruction": "Cut the first 10 seconds"}
    )

    assert response.status_code == 200
    conforms(document(), INSTRUCTIONS, "post", 200, response.json())


def test_a_slow_instruction_answers_as_declared(api: Api) -> None:
    session_id = start_session(api)
    api.queue.instruction_hook = None  # the worker is busy: the job waits past the budget
    app.dependency_overrides[deps.get_instruction_settings] = lambda: InstructionSettings(
        instruction_wait_s=0.05
    )

    response = api.client.post(
        f"{V1}/sessions/{session_id}/instructions", json={"instruction": "Cut the first 10 seconds"}
    )

    assert response.status_code == 202
    conforms(document(), INSTRUCTIONS, "post", 202, response.json())
    assert response.headers["Location"].startswith(f"{V1}/jobs/")


def test_a_finished_instruction_job_answers_as_declared(api: Api) -> None:
    session_id = start_session(api)
    api.client.post(
        f"{V1}/sessions/{session_id}/instructions", json={"instruction": "Cut the first 10 seconds"}
    )
    with api.sessions() as db:
        job_id = db.query(Job).filter(Job.kind == "instruction").one().id

    response = api.client.get(f"{V1}/jobs/{job_id}")

    assert response.status_code == 200 and response.json()["result"]["status"] == "applied"
    conforms(document(), f"{V1}/jobs/{{job_id}}", "get", 200, response.json())


def test_a_session_answers_as_declared(api: Api) -> None:
    session_id = start_session(api)

    timeline = api.client.get(f"{V1}/sessions/{session_id}/timeline")

    assert timeline.status_code == 200
    conforms(document(), f"{V1}/sessions/{{session_id}}/timeline", "get", 200, timeline.json())


def test_ready_answers_as_declared(api: Api) -> None:
    ok = TestClient(app).get("/ready")
    api.redis.down = True
    down = TestClient(app).get("/ready")

    conforms(document(), "/ready", "get", 200, ok.json())
    conforms(document(), "/ready", "get", 503, down.json())
