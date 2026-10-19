"""GET /ready (I8): are the things this service needs reachable right now?

`/health` says the process is up and never looks at anything else. `/ready` checks Postgres
(`SELECT 1`), Redis (`PING`) and storage (`ensure_bucket`), so an orchestrator can hold traffic
back until all three answer. A failure is a 503 with the usual error envelope; which check failed
is named, why is not (a connection error can carry a password), but the log has the type.
"""

import json
import time
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy.exc import OperationalError

from app.api import deps
from app.api.errors import ERRORS
from app.api.main import app
from app.api.settings import ApiSettings
from app.storage.base import StorageError
from tests.fixtures.api import TOKEN
from tests.unit.test_api_routes import Api, api, error_of  # noqa: F401 - the api fixture
from tests.unit.test_logging import Lines, lines  # noqa: F401 - the fixture, reused as is

ALL_OK = {"database": "ok", "redis": "ok", "storage": "ok"}
PASSWORD = "pw-hunter2-4f9d2c81"


def anonymous() -> TestClient:
    return TestClient(app)


def break_database(api: Api) -> None:
    class Broken:
        def __call__(self) -> Any:
            raise OperationalError("SELECT 1", {}, Exception(f"password={PASSWORD} refused"))

    app.dependency_overrides[deps.get_sessions] = lambda: Broken()


def set_timeout(seconds: float) -> None:
    app.dependency_overrides[deps.get_api_settings] = lambda: ApiSettings(
        api_token=SecretStr(TOKEN), ready_timeout_s=seconds
    )


# --- everything is up -----------------------------------------------------------------------


def test_when_everything_answers_it_is_200_and_says_what_it_checked(api: Api) -> None:
    response = anonymous().get("/ready")

    assert response.status_code == 200
    assert response.json() == {"status": "ready", "checks": ALL_OK}
    assert api.probe_store.calls == 1  # storage was really asked


def test_it_needs_no_token_and_is_never_rate_limited(api: Api) -> None:
    statuses = [anonymous().get("/ready").status_code for _ in range(5)]

    assert statuses == [200] * 5 and api.redis.counts == {}


def test_every_response_carries_a_correlation_id(api: Api) -> None:
    response = anonymous().get("/ready", headers={"X-Correlation-Id": "ready-1"})

    assert response.headers["X-Correlation-Id"] == "ready-1"


# --- one thing is down ----------------------------------------------------------------------


def test_postgres_down_is_a_503_naming_only_the_database(api: Api) -> None:
    break_database(api)

    response = anonymous().get("/ready")

    error = error_of(response)
    assert response.status_code == 503 and error["code"] == "NOT_READY"
    assert error["retryable"] is True
    assert error["details"] == {"checks": {**ALL_OK, "database": "failed"}}


def test_redis_down_is_a_503_naming_only_redis(api: Api) -> None:
    api.redis.down = True

    response = anonymous().get("/ready")

    assert response.status_code == 503
    assert error_of(response)["details"] == {"checks": {**ALL_OK, "redis": "failed"}}


def test_storage_down_is_a_503_naming_only_storage(api: Api) -> None:
    api.probe_store.error = StorageError("STORAGE_UNAVAILABLE", "bucket incubrix at s3.internal")

    response = anonymous().get("/ready")

    assert response.status_code == 503
    assert error_of(response)["details"] == {"checks": {**ALL_OK, "storage": "failed"}}


def test_several_down_at_once_are_all_named(api: Api) -> None:
    break_database(api)
    api.redis.down = True
    api.probe_store.error = StorageError("STORAGE_ACCESS_DENIED", "denied")

    checks = error_of(anonymous().get("/ready"))["details"]["checks"]

    assert checks == {"database": "failed", "redis": "failed", "storage": "failed"}


def test_the_answer_never_holds_the_reason(api: Api) -> None:
    break_database(api)
    api.probe_store.error = StorageError("STORAGE_UNAVAILABLE", "secret/storage/key/abc.mp4")

    text = anonymous().get("/ready").text

    assert PASSWORD not in text and "secret/storage" not in text and "OperationalError" not in text


def test_the_log_has_the_check_and_the_exception_type_but_no_password(
    api: Api, lines: Lines, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)  # not redaction: our code must not log it
    break_database(api)

    anonymous().get("/ready", headers={"X-Correlation-Id": "ready-2"})

    warnings = [line for line in lines.all() if line["level"] == "WARNING"]
    [line] = [w for w in warnings if "database" in w["message"]]
    assert "OperationalError" in line["message"] and line["correlation_id"] == "ready-2"
    assert PASSWORD not in lines.text()


def test_a_dependency_that_cannot_even_be_built_is_a_failed_check_not_a_500(api: Api) -> None:
    def no_database() -> Any:
        raise ValueError("DATABASE_URL is not set")  # what get_session_factory does unconfigured

    app.dependency_overrides[deps.get_sessions] = no_database

    response = anonymous().get("/ready")

    assert response.status_code == 503 and error_of(response)["code"] == "NOT_READY"


def test_a_check_that_hangs_is_reported_as_a_timeout_within_the_limit(api: Api) -> None:
    set_timeout(0.2)
    api.probe_store.delay_s = 2.0
    started = time.monotonic()

    response = anonymous().get("/ready")

    assert time.monotonic() - started < 1.5  # did not wait the two seconds
    assert response.status_code == 503
    assert error_of(response)["details"]["checks"] == {**ALL_OK, "storage": "timeout"}


def test_health_stays_a_plain_liveness_check_while_everything_is_down(api: Api) -> None:
    break_database(api)
    api.redis.down = True
    api.probe_store.error = StorageError("STORAGE_UNAVAILABLE", "x")

    health = anonymous().get("/health")

    assert health.status_code == 200 and health.json() == {"status": "ok"}
    assert api.probe_store.calls == 0  # /health did not look


# --- the contract and the registry ----------------------------------------------------------


def test_the_code_is_a_retryable_503_in_the_registry() -> None:
    assert ERRORS["NOT_READY"].status == 503 and ERRORS["NOT_READY"].retryable is True


def test_the_timeout_comes_from_the_environment_with_a_sensible_default() -> None:
    assert 0 < ApiSettings().ready_timeout_s <= 10


def test_the_openapi_document_describes_both_answers() -> None:
    operation = app.openapi()["paths"]["/ready"]["get"]

    assert {"200", "503"} <= set(operation["responses"])
    assert not operation.get("security")  # open, like /health


def test_a_success_body_is_plain_json(api: Api) -> None:
    assert json.loads(anonymous().get("/ready").text)["status"] == "ready"
