"""The error envelope as the routes and the job view use it (I5).

The registry and the README are checked in test_error_registry.py. These tests are about the
two places a user meets an error: the body of a failed request and the `error` of a failed job.
Both are the same `{code, message, retryable, details}`, and the message is ours, never text
taken from an exception.
"""

from typing import Any

import pytest

from app.api.errors import ERRORS
from app.api.schemas import ErrorBody, JobView
from tests.unit.test_api_routes import V1, Api, api, error_of, make_job  # noqa: F401

ENVELOPE_KEYS = {"code", "message", "retryable", "details"}


def job_error(api: Api, **fields: Any) -> dict[str, Any]:
    make_job(api, status="failed", **fields)
    error: dict[str, Any] = api.client.get(f"{V1}/jobs/j1").json()["error"]
    return error


def test_a_failed_job_has_the_message_from_the_registry_not_a_placeholder(api: Api) -> None:
    error = job_error(api, error_code="STT_PROVIDER_UNAVAILABLE", retryable=True)

    assert error["message"] == ERRORS["STT_PROVIDER_UNAVAILABLE"].message
    assert "README" not in error["message"]


def test_a_failed_job_error_has_the_same_four_fields_as_a_failed_request(api: Api) -> None:
    job = job_error(api, error_code="NO_AUDIO_TRACK")
    request = error_of(api.client.get(f"{V1}/jobs/nope"))

    assert set(job) == set(request) == ENVELOPE_KEYS
    assert job["details"] == {}


def test_the_job_view_and_the_envelope_share_one_model() -> None:
    assert JobView.model_fields["error"].annotation == ErrorBody | None


@pytest.mark.parametrize(
    ("code", "retryable"),
    [("INTAKE_TIMEOUT", True), ("RENDER_SYNC_FAILED", False), ("URL_FETCH_FAILED", True)],
)
def test_a_failed_job_keeps_the_retryable_flag_the_worker_stored(
    api: Api,
    code: str,
    retryable: bool,
) -> None:
    assert job_error(api, error_code=code, retryable=retryable)["retryable"] is retryable


def test_a_failed_job_without_a_stored_code_is_an_internal_error(api: Api) -> None:
    error = job_error(api)

    assert error["code"] == "INTERNAL_ERROR"


def test_a_stored_code_the_registry_has_never_heard_of_is_not_passed_on(api: Api) -> None:
    error = job_error(api, error_code="SOMETHING_FROM_AN_OLDER_VERSION")

    assert error["code"] == "INTERNAL_ERROR"
    assert "OLDER_VERSION" not in str(error)


def test_a_job_that_did_not_fail_has_no_error(api: Api) -> None:
    make_job(api, status="running")

    assert api.client.get(f"{V1}/jobs/j1").json()["error"] is None


def test_the_new_codes_are_in_the_registry() -> None:
    assert ERRORS["TIMELINE_SOURCE_MISMATCH"].status == 409
    assert ERRORS["INTERNAL_ERROR"].status == 500
    assert ERRORS["IDEMPOTENCY_KEY_REUSED"].status == 422
    assert (
        ERRORS["IDEMPOTENCY_IN_PROGRESS"].status,
        ERRORS["IDEMPOTENCY_IN_PROGRESS"].retryable,
    ) == (
        409,
        True,
    )


# --- errors the framework makes itself ------------------------------------------------------


def test_an_unknown_path_is_the_not_found_envelope(api: Api) -> None:
    response = api.client.get(f"{V1}/no-such-thing")

    error = error_of(response)
    assert response.status_code == 404 and set(error) == ENVELOPE_KEYS
    assert error["code"] == "NOT_FOUND" and error["details"] == {"resource": "route"}


def test_a_wrong_method_is_an_envelope_that_keeps_the_allow_header(api: Api) -> None:
    response = api.client.delete(f"{V1}/jobs/j1")

    error = error_of(response)
    assert response.status_code == 405 and error["code"] == "METHOD_NOT_ALLOWED"
    assert "GET" in response.headers["allow"] and set(error) == ENVELOPE_KEYS


def test_an_unreadable_json_body_is_a_validation_error(api: Api) -> None:
    response = api.client.post(
        f"{V1}/sessions", content=b"{bad", headers={"Content-Type": "application/json"}
    )

    assert response.status_code == 422 and error_of(response)["code"] == "VALIDATION_FAILED"


def test_no_response_from_the_api_uses_the_framework_detail_shape(api: Api) -> None:
    probes = [
        api.client.get(f"{V1}/nope"),
        api.client.delete(f"{V1}/jobs/j1"),
        api.client.get(f"{V1}/jobs/nope"),
        api.client.post(f"{V1}/sessions", json={}),
        api.client.post(f"{V1}/videos"),
    ]

    for response in probes:
        assert "detail" not in response.json(), response.request.url
