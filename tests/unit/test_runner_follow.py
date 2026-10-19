"""The runner's one "submit and follow to completion" helper (I10, I3, I4, I8).

POST; a 2xx that is not 202 is the outcome itself; a 202 is a job, polled at its Location until it
ends. Instructions, uploads, sessions and renders all go through this one function.
"""

import json
from typing import Any

import pytest

from runner.follow import Finished, Poll, finished, submit_and_follow
from runner.http import json_body
from tests.fixtures.runner import ScriptedTransport, answer, job, reply

INSTRUCTIONS = "/api/v1/sessions/ses_1/instructions"
FAST = Poll(interval_s=0.0, timeout_s=60.0, sleep=lambda _: None)


def follow(transport: ScriptedTransport, path: str = INSTRUCTIONS, **kwargs: Any) -> Any:
    options: dict[str, Any] = {"key": "run1:s:1:edit", "correlation_id": "run1:s:1", "poll": FAST}
    options.update(kwargs)
    return submit_and_follow(transport, path, json_body({"instruction": "undo"}), **options)


# --- the stop rule (finished) --------------------------------------------------------------


@pytest.mark.parametrize("status", ["queued", "running"])
def test_a_job_still_going_is_not_finished(status: str) -> None:
    assert finished(job("job_1", status)) is None


def test_a_succeeded_instruction_job_is_finished_with_its_result_as_the_body() -> None:
    done = answer(summary="Undid: Cut 0:00-0:10.")
    assert finished(job("job_1", "succeeded", result=done)) == Finished(body=done, error=None)


def test_a_succeeded_job_without_a_result_is_finished_with_the_job_view_as_the_body() -> None:
    view = job("job_2", "succeeded", kind="render", links={"output": "memory://o.mp4"})
    assert finished(view) == Finished(body=view, error=None)


def test_a_failed_job_is_finished_with_its_error() -> None:
    error = {"code": "RENDER_SYNC_FAILED", "message": "off", "retryable": False, "details": {}}
    assert finished(job("job_3", "failed", error=error)) == Finished(body=None, error=error)


# --- the helper -----------------------------------------------------------------------------


def test_a_200_is_the_answer_with_no_poll() -> None:
    done = answer()
    transport = ScriptedTransport([reply(200, done)])
    outcome = follow(transport)
    assert (outcome.http_status, outcome.path, outcome.polls) == (200, "200", 0)
    assert outcome.body == done and outcome.error is None and outcome.job is None
    assert [s.method for s in transport.sent] == ["POST"]


def test_a_201_is_also_the_outcome_itself() -> None:
    created = {"session_id": "ses_1", "video_id": "vid_1"}
    outcome = follow(ScriptedTransport([reply(201, created)]), path="/api/v1/sessions")
    assert (outcome.http_status, outcome.path, outcome.body) == (201, "200", created)


def test_a_202_is_polled_until_succeeded_and_the_result_is_the_answer() -> None:
    done = answer()
    transport = ScriptedTransport(
        [
            reply(202, job("job_7", "queued"), location="/api/v1/jobs/job_7"),
            reply(200, job("job_7", "queued")),
            reply(200, job("job_7", "running")),
            reply(200, job("job_7", "succeeded", result=done)),
        ]
    )
    outcome = follow(transport)
    assert (outcome.http_status, outcome.path, outcome.polls) == (202, "202", 3)
    assert outcome.body == done and outcome.error is None
    assert outcome.job is not None and outcome.job["status"] == "succeeded"
    assert [(s.method, s.path) for s in transport.sent[1:]] == [("GET", "/api/v1/jobs/job_7")] * 3


def test_without_a_location_the_job_id_is_polled() -> None:
    done = answer()
    transport = ScriptedTransport(
        [reply(202, job("job_8", "queued")), reply(200, job("job_8", "succeeded", result=done))]
    )
    assert follow(transport).body == done
    assert transport.sent[1].path == "/api/v1/jobs/job_8"


def test_a_render_202_ends_with_the_job_view_and_its_links() -> None:
    """The same function, no render branch: a job without a `result` is its own outcome."""
    view = job("job_9", "succeeded", kind="render", links={"output": "u", "manifest": "m"})
    transport = ScriptedTransport(
        [
            reply(202, job("job_9", "queued", kind="render"), location="/api/v1/jobs/job_9"),
            reply(200, view),
        ]
    )
    outcome = follow(transport, path="/api/v1/sessions/ses_1/render")
    assert outcome.path == "202" and outcome.body == view and outcome.body["links"]["manifest"]


def test_a_failed_job_becomes_the_error_envelope() -> None:
    error = {"code": "INSTRUCTION_TIMEOUT", "message": "slow", "retryable": True, "details": {}}
    transport = ScriptedTransport(
        [
            reply(202, job("job_4", "queued"), location="/api/v1/jobs/job_4"),
            reply(200, job("job_4", "failed", error=error)),
        ]
    )
    outcome = follow(transport)
    assert outcome.error == error and outcome.body is None and outcome.path == "202"


def test_an_error_reply_becomes_the_error_envelope() -> None:
    error = {"code": "NOT_FOUND", "message": "No such session", "retryable": False, "details": {}}
    outcome = follow(ScriptedTransport([reply(404, {"error": error})]))
    assert (outcome.http_status, outcome.error, outcome.body) == (404, error, None)


def test_an_error_reply_that_is_not_our_envelope_still_has_a_code() -> None:
    outcome = follow(ScriptedTransport([reply(502, None)]))
    assert outcome.error is not None and outcome.error["code"] == "RUNNER_HTTP_ERROR"
    assert "502" in outcome.error["message"]


def test_post_carries_idempotency_key_and_correlation_id_and_polls_carry_neither() -> None:
    transport = ScriptedTransport(
        [
            reply(202, job("job_5", "queued"), location="/api/v1/jobs/job_5"),
            reply(200, job("job_5", "running")),
            reply(200, job("job_5", "succeeded", result=answer())),
        ]
    )
    follow(transport, key="run1:worked:3:edit", correlation_id="run1:worked:3")
    post, *polls = transport.sent
    assert post.headers["Idempotency-Key"] == "run1:worked:3:edit"
    assert post.headers["X-Correlation-Id"] == "run1:worked:3"
    assert post.headers["Content-Type"] == "application/json"
    assert json.loads(post.body or b"") == {"instruction": "undo"}
    for poll in polls:
        assert "Idempotency-Key" not in poll.headers and "X-Correlation-Id" not in poll.headers
        assert poll.body is None


def test_polling_stops_at_the_timeout_with_RUNNER_TIMEOUT() -> None:
    now = [0.0]

    def sleep(seconds: float) -> None:
        now[0] += seconds

    poll = Poll(interval_s=1.0, timeout_s=3.0, sleep=sleep, clock=lambda: now[0])
    transport = ScriptedTransport(
        [reply(202, job("job_6", "queued"), location="/api/v1/jobs/job_6")]
        + [reply(200, job("job_6", "running")) for _ in range(10)]
    )
    outcome = follow(transport, poll=poll)
    assert outcome.error is not None and outcome.error["code"] == "RUNNER_TIMEOUT"
    assert outcome.error["details"]["job_id"] == "job_6"
    assert outcome.job is not None and outcome.job["status"] == "running"
    assert 3 <= outcome.polls <= 4  # it gave up at about the limit, not after every scripted reply


def test_a_server_that_cannot_be_reached_is_an_error_not_a_crash() -> None:
    from runner.http import TransportError

    class Down:
        def request(self, *args: Any, **kwargs: Any) -> Any:
            raise TransportError("connection refused")

        def fetch(self, url: str) -> bytes:
            raise TransportError("connection refused")

    outcome = submit_and_follow(
        Down(), INSTRUCTIONS, json_body({}), key="k", correlation_id="c", poll=FAST
    )
    assert outcome.error is not None and outcome.error["code"] == "RUNNER_UNREACHABLE"


def test_a_retryable_error_is_retried_with_the_same_key_and_headers() -> None:
    busy = {"code": "RATE_LIMITED", "message": "slow down", "retryable": True, "details": {}}
    done = answer()
    transport = ScriptedTransport([reply(429, {"error": busy}), reply(200, done)])
    outcome = follow(transport, retries=1)
    assert outcome.body == done and outcome.attempts == 2
    first, second = transport.sent
    assert first.headers == second.headers and first.body == second.body


def test_an_error_that_is_not_retryable_is_not_retried() -> None:
    bad = {"code": "VALIDATION_FAILED", "message": "no", "retryable": False, "details": {}}
    transport = ScriptedTransport([reply(422, {"error": bad})])
    outcome = follow(transport, retries=3)
    assert outcome.error == bad and outcome.attempts == 1 and len(transport.sent) == 1


def limited(retry_after_s: int = 3) -> Any:
    error = {
        "code": "RATE_LIMITED",
        "message": "Too many requests.",
        "retryable": True,
        "details": {"limit": 120, "retry_after_s": retry_after_s, "window_s": 60},
    }
    return reply(429, {"error": error})


def test_a_rate_limited_post_waits_the_retry_after_before_resending() -> None:
    waits: list[float] = []
    poll = Poll(interval_s=0.5, timeout_s=60.0, sleep=waits.append)
    transport = ScriptedTransport([limited(3), reply(200, answer())])
    outcome = follow(transport, poll=poll, retries=1)
    assert outcome.body == answer() and waits == [3]


def test_a_rate_limited_poll_waits_and_keeps_polling_the_same_job() -> None:
    """A 429 on a GET is the limiter, not the job: the job is still there to poll."""
    waits: list[float] = []
    poll = Poll(interval_s=0.5, timeout_s=60.0, sleep=waits.append)
    done = answer()
    transport = ScriptedTransport(
        [
            reply(202, job("job_l", "queued"), location="/api/v1/jobs/job_l"),
            limited(4),
            reply(200, job("job_l", "succeeded", result=done)),
        ]
    )
    outcome = follow(transport, poll=poll)
    assert outcome.body == done and outcome.error is None and outcome.attempts == 1
    assert waits == [4] and [s.method for s in transport.sent] == ["POST", "GET", "GET"]


def test_the_default_poll_stays_under_the_api_s_120_requests_a_minute() -> None:
    assert 60 / Poll().interval_s < 120


def test_a_limiter_that_never_lets_up_still_ends_at_the_timeout() -> None:
    now = [0.0]

    def sleep(seconds: float) -> None:
        now[0] += seconds

    poll = Poll(interval_s=1.0, timeout_s=10.0, sleep=sleep, clock=lambda: now[0])
    transport = ScriptedTransport(
        [reply(202, job("job_z", "queued"), location="/api/v1/jobs/job_z")]
        + [limited(3) for _ in range(20)]
    )
    outcome = follow(transport, poll=poll)
    assert outcome.error is not None and outcome.error["code"] == "RUNNER_TIMEOUT"
    assert len(transport.sent) <= 6
