"""Submit and follow to completion: the one pattern every runner POST goes through.

POST with an Idempotency-Key and an X-Correlation-Id. A 2xx that is not 202 is the outcome
itself. A 202 is a job: poll GET /jobs/{id} (no keys on polls) until it ends. Uploads, sessions,
instructions, answers and renders all use this; there is no per-kind branch.
"""

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from runner.http import Body, Reply, Transport, TransportError

JOBS = "/api/v1/jobs"


@dataclass(frozen=True)
class Poll:
    interval_s: float = 1.0  # 60 polls a minute, under the API's default 120 requests a minute
    timeout_s: float = 1800.0  # the AMI render is 21 minutes of video
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.monotonic


@dataclass(frozen=True)
class Finished:
    body: dict[str, Any] | None  # the outcome when the job succeeded
    error: dict[str, Any] | None  # the error envelope's inside when it failed


@dataclass
class Outcome:
    http_status: int  # of the POST
    path: Literal["200", "202"]  # "200": answered in the POST's reply (200 or 201); "202": polled
    body: dict[str, Any] | None = None
    error: dict[str, Any] | None = None  # {"code", "message", "retryable", "details"}
    job: dict[str, Any] | None = None  # the last job view seen while polling
    polls: int = 0
    attempts: int = 1


def _error(code: str, message: str, **details: Any) -> dict[str, Any]:
    """A runner-side error, shaped like the API's envelope so results read the same."""
    return {"code": code, "message": message, "retryable": False, "details": details}


def _error_of(reply: Reply) -> dict[str, Any]:
    if isinstance(reply.body, dict) and isinstance(reply.body.get("error"), dict):
        inner: dict[str, Any] = reply.body["error"]
        return inner
    return _error("RUNNER_HTTP_ERROR", f"HTTP {reply.status} with no error envelope")


def _retry_after(reply: Reply | None, error: dict[str, Any] | None, poll: Poll) -> float:
    """How long to wait before asking again: the server's Retry-After when it gave one."""
    given: Any = (error or {}).get("details", {}).get("retry_after_s")
    if given is None and reply is not None:
        given = reply.headers.get("retry-after")
    try:
        return max(poll.interval_s, float(given))
    except (TypeError, ValueError):
        return poll.interval_s


def finished(job: dict[str, Any]) -> Finished | None:
    """What one polled job view means: None to poll again, or how the job ended.

    The four public statuses are queued, running, succeeded and failed. An instruction job's
    answer is its `result`; an upload or render job has no result, and the job view itself (with
    its `video_id` or `links`) is what the caller needs.
    """
    status = job.get("status")
    if status in ("queued", "running"):
        return None
    if status == "failed":
        error = job.get("error") or {}
        return Finished(body=None, error=error or _error("RUNNER_HTTP_ERROR", "failed, no error"))
    if status == "succeeded":
        result = job.get("result")
        return Finished(body=result if result is not None else job, error=None)
    return Finished(body=None, error=_error("RUNNER_UNEXPECTED_STATUS", f"job status {status!r}"))


def _follow_once(
    transport: Transport, path: str, body: Body | None, headers: dict[str, str], poll: Poll
) -> Outcome:
    try:
        reply = transport.request("POST", path, headers, body[0] if body else None)
    except TransportError as error:
        return Outcome(0, "200", error=_error("RUNNER_UNREACHABLE", str(error)))
    if reply.status != 202:
        if 200 <= reply.status < 300:
            return Outcome(reply.status, "200", body=reply.body)
        return Outcome(reply.status, "200", error=_error_of(reply))

    accepted: dict[str, Any] = reply.body or {}
    job_id = str(accepted.get("job_id", ""))
    where = reply.headers.get("location") or f"{JOBS}/{job_id}"
    outcome = Outcome(202, "202", job=accepted)
    deadline = poll.clock() + poll.timeout_s
    while True:
        try:
            seen = transport.request("GET", where, {})
        except TransportError as error:
            outcome.error = _error("RUNNER_UNREACHABLE", str(error), job_id=job_id)
            return outcome
        if seen.status == 429 and poll.clock() < deadline:  # the limiter, not the job: wait
            poll.sleep(_retry_after(seen, _error_of(seen), poll))
            continue
        if seen.status == 429:
            outcome.error = _error(
                "RUNNER_TIMEOUT", f"The job did not end within {poll.timeout_s:g} s", job_id=job_id
            )
            return outcome
        outcome.polls += 1
        if seen.status != 200 or not isinstance(seen.body, dict):
            outcome.error = _error_of(seen)
            return outcome
        outcome.job = seen.body
        end = finished(seen.body)
        if end is not None:
            outcome.body, outcome.error = end.body, end.error
            return outcome
        if poll.clock() >= deadline:
            outcome.error = _error(
                "RUNNER_TIMEOUT", f"The job did not end within {poll.timeout_s:g} s", job_id=job_id
            )
            return outcome
        poll.sleep(poll.interval_s)


def submit_and_follow(
    transport: Transport,
    path: str,
    body: Body | None,
    *,
    key: str,
    correlation_id: str,
    poll: Poll,
    retries: int = 0,
) -> Outcome:
    """POST `body` to `path` and follow it to the end. A retryable error is sent again, up to
    `retries` times, with the same key, so the server never does the work twice (I4)."""
    headers = {"Idempotency-Key": key, "X-Correlation-Id": correlation_id}
    if body is not None:
        headers["Content-Type"] = body[1]
    attempts = 0
    while True:
        attempts += 1
        outcome = _follow_once(transport, path, body, headers, poll)
        outcome.attempts = attempts
        retryable = outcome.error is not None and (
            outcome.error.get("retryable") is True or outcome.error["code"] == "RUNNER_UNREACHABLE"
        )
        if not retryable or attempts > retries:
            return outcome
        poll.sleep(_retry_after(None, outcome.error, poll))
