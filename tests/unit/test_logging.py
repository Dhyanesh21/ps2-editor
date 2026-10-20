"""Structured JSON logs with job_id and X-Correlation-Id (I8), and no secret in any of them.

A log line is a single JSON object. The correlation id comes in on a request header (or is made
up), goes back out on the response, and travels to the job as an argument so the worker's lines
carry the same id.
"""

import inspect
import io
import json
import logging
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app.api.correlation import CorrelationMiddleware
from app.api.errors import ERRORS, install_handlers
from app.db import Job, Video
from app.jobs.fetch import fetch_job, submit_url
from app.jobs.intake import intake_job, run_intake
from app.jobs.render import render_job
from app.logs import JsonFormatter, bind, configure_logging, current_correlation_id
from app.media.stt import MockSTT
from app.storage.memory import InMemoryObjectStore
from tests.fixtures.api import DEEPGRAM_SAMPLE, FakeQueue
from tests.unit.test_api_routes import Api, api  # noqa: F401 - the fixture, reused as is

SECRETS = {
    "API_TOKEN": "tok-7f3a9c1e5b2d4a60",
    "CALLBACK_HMAC_KEY": "hmac-b81d0c77e94f23aa",
    "GROQ_API_KEY": "gsk_live_0123456789abcdef",
    "LLM_API_KEY": "vendor-live-fedcba9876543210",
    "DEEPGRAM_API_KEY": "dg-9a8b7c6d5e4f3a2b",
}


class Lines:
    """Everything logged while a test runs, as the JSON text that would reach stdout."""

    def __init__(self) -> None:
        self.stream = io.StringIO()

    def all(self) -> list[dict[str, Any]]:
        text = self.stream.getvalue()
        return [json.loads(line) for line in text.splitlines() if line.strip()]

    def text(self) -> str:
        return self.stream.getvalue()


@pytest.fixture
def lines() -> Iterator[Lines]:
    captured = Lines()
    handler = logging.StreamHandler(captured.stream)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    before = (root.level, list(root.handlers))
    root.handlers = [handler]
    root.setLevel(logging.INFO)
    yield captured
    root.setLevel(before[0])
    root.handlers = before[1]


@pytest.fixture
def secrets(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    for name, value in SECRETS.items():
        monkeypatch.setenv(name, value)
    return SECRETS


# --- the shape of a line --------------------------------------------------------------------


def test_a_line_is_one_json_object_with_the_basic_fields(lines: Lines) -> None:
    logging.getLogger("app.test").warning("something %s", "happened")

    [line] = lines.all()
    assert line["message"] == "something happened"
    assert line["level"] == "WARNING" and line["logger"] == "app.test"
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?Z", line["timestamp"])
    assert lines.text().count("\n") == 1  # one line, so a log shipper can split on newlines


def test_job_id_and_correlation_id_appear_only_when_bound(lines: Lines) -> None:
    log = logging.getLogger("app.test")
    log.info("outside")
    with bind(correlation_id="req-1", job_id="job-9"):
        log.info("inside")
    log.info("after")

    outside, inside, after = lines.all()
    assert "job_id" not in outside and "correlation_id" not in outside
    assert (inside["job_id"], inside["correlation_id"]) == ("job-9", "req-1")
    assert "job_id" not in after and "correlation_id" not in after


def test_an_exception_is_logged_with_its_traceback_in_the_same_line(lines: Lines) -> None:
    try:
        raise RuntimeError("boom")
    except RuntimeError:
        logging.getLogger("app.test").exception("it broke")

    [line] = lines.all()
    assert "RuntimeError: boom" in line["exception"]


def test_configure_logging_is_safe_to_call_twice(lines: Lines) -> None:
    configure_logging()
    configure_logging()

    handlers = [h for h in logging.getLogger().handlers if isinstance(h.formatter, JsonFormatter)]
    assert len(handlers) == 1


# --- no secret in a log line ----------------------------------------------------------------


def test_a_secret_in_a_message_is_replaced(lines: Lines, secrets: dict[str, str]) -> None:
    log = logging.getLogger("app.test")
    for value in secrets.values():
        log.error("the value was %s", value)

    assert not any(value in lines.text() for value in secrets.values())
    assert lines.text().count("[REDACTED]") == len(secrets)


def test_a_secret_inside_a_traceback_is_replaced(lines: Lines, secrets: dict[str, str]) -> None:
    try:
        raise RuntimeError(f"rejected token {secrets['API_TOKEN']}")
    except RuntimeError:
        logging.getLogger("app.test").exception("call failed")

    assert secrets["API_TOKEN"] not in lines.text()
    assert "[REDACTED]" in lines.text()


def test_a_database_password_in_a_url_is_replaced(
    lines: Lines, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://app:pw-4f9d2c81@db:5432/x")
    monkeypatch.setenv("S3_SECRET_KEY", "s3-secret-0a1b2c3d")

    logging.getLogger("app.test").error("connect failed: postgresql://app:pw-4f9d2c81@db:5432/x")

    assert "pw-4f9d2c81" not in lines.text()


def test_a_secret_set_after_start_up_is_still_replaced(
    lines: Lines, monkeypatch: pytest.MonkeyPatch
) -> None:
    configure_logging()
    monkeypatch.setenv("API_TOKEN", "late-token-12345678")

    logging.getLogger("app.test").error("got late-token-12345678")

    assert "late-token-12345678" not in lines.text()


def test_the_idempotency_key_and_ordinary_words_are_kept(
    lines: Lines, secrets: dict[str, str]
) -> None:
    logging.getLogger("app.test").info("replayed Idempotency-Key=order-2024-001 for job abc")

    [line] = lines.all()
    assert line["message"] == "replayed Idempotency-Key=order-2024-001 for job abc"


# --- the correlation id on requests ---------------------------------------------------------


def test_every_response_carries_a_correlation_id(api: Api) -> None:
    response = api.client.get("/health")

    assert re.fullmatch(r"[0-9a-f]{32}", response.headers["X-Correlation-Id"])


def test_the_id_sent_by_the_caller_is_echoed(api: Api) -> None:
    response = api.client.get("/health", headers={"X-Correlation-Id": "client-req-42"})

    assert response.headers["X-Correlation-Id"] == "client-req-42"


@pytest.mark.parametrize("sent", ["has space", "x" * 129, "a;b", 'quote"id', ""])
def test_an_unsafe_id_is_replaced_not_logged(api: Api, sent: str) -> None:
    response = api.client.get("/health", headers={"X-Correlation-Id": sent})

    assert re.fullmatch(r"[0-9a-f]{32}", response.headers["X-Correlation-Id"])


def test_an_error_response_carries_the_id_too(api: Api) -> None:
    response = api.client.get("/api/v1/jobs/nope", headers={"X-Correlation-Id": "c-1"})

    assert response.status_code == 404 and response.headers["X-Correlation-Id"] == "c-1"


def test_the_refusal_of_a_too_large_body_carries_the_id_too(api: Api) -> None:
    response = api.client.post(
        "/api/v1/sessions",
        content=b"{" + b" " * (1024 * 1024 + 10) + b"}",  # just over MAX_JSON_BYTES
        headers={"X-Correlation-Id": "c-2", "Content-Type": "application/json"},
    )

    assert response.status_code == 413 and response.headers["X-Correlation-Id"] == "c-2"


def test_each_request_is_logged_once_with_its_id_status_and_duration(
    api: Api,
    lines: Lines,
) -> None:
    api.client.get("/api/v1/jobs/nope", headers={"X-Correlation-Id": "c-3"})

    [line] = [item for item in lines.all() if item["logger"] == "app.access"]
    assert line["correlation_id"] == "c-3"
    assert (line["method"], line["path"], line["status"]) == ("GET", "/api/v1/jobs/nope", 404)
    assert isinstance(line["duration_ms"], int) and line["duration_ms"] >= 0


def test_the_query_string_is_not_logged(api: Api, lines: Lines) -> None:
    api.client.get("/health?token=abc123secretvalue")

    ours = [item for item in lines.all() if item["logger"].startswith("app")]
    assert ours and "abc123secretvalue" not in json.dumps(ours)  # the test client logs its own URL


# --- an unexpected failure ------------------------------------------------------------------


@pytest.fixture
def broken() -> TestClient:
    app = FastAPI()
    install_handlers(app)
    app.add_middleware(CorrelationMiddleware)

    @app.get("/boom")
    def boom() -> None:
        raise RuntimeError("the database at db.internal:5432 said no")

    return TestClient(app)


def test_an_unexpected_error_is_a_json_envelope_without_the_exception_text(
    broken: TestClient, lines: Lines
) -> None:
    response = broken.get("/boom", headers={"X-Correlation-Id": "c-4"})

    error = response.json()["error"]
    assert response.status_code == 500 and response.headers["content-type"] == "application/json"
    assert (
        error["code"] == "INTERNAL_ERROR" and error["message"] == ERRORS["INTERNAL_ERROR"].message
    )
    assert error["retryable"] is False
    assert error["details"] == {"correlation_id": "c-4"}  # what a user quotes to the operator
    assert "db.internal" not in response.text and "RuntimeError" not in response.text
    assert response.headers["X-Correlation-Id"] == "c-4"


def test_an_unexpected_error_is_logged_with_the_cause_and_the_id(
    broken: TestClient, lines: Lines
) -> None:
    broken.get("/boom", headers={"X-Correlation-Id": "c-5"})

    [failure] = [item for item in lines.all() if item["level"] == "ERROR"]
    assert failure["correlation_id"] == "c-5"
    assert "RuntimeError: the database at db.internal:5432 said no" in failure["exception"]


# --- jobs carry the id ----------------------------------------------------------------------


def test_the_job_entry_points_accept_a_correlation_id() -> None:
    for entry in (intake_job, fetch_job, render_job):
        parameter = inspect.signature(entry).parameters["correlation_id"]
        assert parameter.default is None


def test_a_queued_job_is_given_the_id_of_the_request_that_queued_it(
    api: Api,
) -> None:
    api.client.post(
        "/api/v1/videos",
        json={"url": "https://example.com/a.mp4"},
        headers={"X-Correlation-Id": "c-6"},
    )

    [(func, _, kwargs)] = api.queue.calls
    assert func is fetch_job and kwargs["correlation_id"] == "c-6"


def test_outside_a_request_no_id_is_passed(api: Api) -> None:
    queue = FakeQueue()
    with api.sessions() as db:
        submit_url(db, "https://example.com/a.mp4", queue)

    assert "correlation_id" not in queue.calls[0][2] and current_correlation_id() is None


def test_a_failing_job_logs_its_job_id_and_the_requests_correlation_id(
    sessions_with_job: tuple[sessionmaker[Session], str], lines: Lines, tmp_path: Path
) -> None:
    sessions, job_id = sessions_with_job

    run_intake(
        job_id,
        session_factory=sessions,
        store=InMemoryObjectStore(),  # the original is missing, so the job fails at once
        stt=MockSTT(DEEPGRAM_SAMPLE),
        work_dir=tmp_path,
        correlation_id="c-7",
    )

    [failure] = [item for item in lines.all() if "failed" in item["message"]]
    assert (failure["job_id"], failure["correlation_id"]) == (job_id, "c-7")
    assert "STORAGE_NOT_FOUND" in failure["message"]


@pytest.fixture
def sessions_with_job(api: Api) -> tuple[sessionmaker[Session], str]:
    with api.sessions() as db:
        db.add(Video(id="v_x", sha256="cd" * 32, status="pending"))
        db.add(Job(id="job-log-1", kind="intake", video_id="v_x"))
        db.commit()
    return api.sessions, "job-log-1"
