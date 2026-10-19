"""Every instruction is a job (I3): the route waits a measured time, then answers 200 or 202.

`POST /sessions/{id}/instructions` makes a Job, queues it, and waits up to INSTRUCTION_WAIT_S for it
to end. Finished in time: 200 with the full answer, as before. Not finished: 202 and a job id, and
the client polls `GET /jobs/{job_id}` like for any other job, where the answer is `result`.

The slow cases are real, not timed: a worker thread runs the real job body while a gate holds the
language-model call (or the worker's start) shut, so "slower than the budget" is forced and the
answer that finally arrives is the real one. They use a file database because the in-memory one
shares a single connection and is not safe across two threads.
"""

import json
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from rq import Queue
from rq.timeouts import JobTimeoutException
from sqlalchemy import inspect

from app.api import deps
from app.api.errors import ERRORS
from app.api.main import app
from app.api.schemas import JobView
from app.db import Job, JobCallback, JobResult, Video, make_engine
from app.engine.apply import Deps
from app.engine.validator import LanguageError
from app.jobs.callbacks import SIGNATURE_HEADER, deliver, verify
from app.jobs.instructions import InstructionSettings, instruction_job, run_instruction_job
from app.jobs.sessions import create_session, run_instruction
from app.media.errors import MediaError
from app.parser.llm import Parser
from tests.fixtures.api import CALLBACK_KEY, GatedParser, gated_deps, mock_deps
from tests.unit.test_api_routes import (  # noqa: F401 - the api fixture, reused as is
    V1,
    Api,
    api,
    error_of,
    make_api,
    make_job,
    ready_video,
    start_session,
)
from tests.unit.test_callbacks import Sender, resolves_to
from tests.unit.test_callbacks import settings as callback_settings
from tests.unit.test_logging import Lines, lines  # noqa: F401 - the fixture, reused as is
from tests.unit.test_url_fetch import PUBLIC

CUT = "Cut the first 10 seconds"  # reaches the language-model parser, then applies
WAIT_S = 0.3  # the budget the slow tests use, so a held job is a 202 in a third of a second


def post(api: Api, session_id: str, text: str = CUT, **kwargs: Any) -> Any:
    return api.client.post(
        f"{V1}/sessions/{session_id}/instructions", json={"instruction": text}, **kwargs
    )


def instruction_jobs(api: Api) -> list[Job]:
    with api.sessions() as db:
        return list(db.query(Job).filter(Job.kind == "instruction"))


def stored_result(api: Api, job_id: str) -> dict[str, Any] | None:
    with api.sessions() as db:
        row = db.get(JobResult, job_id)
        return None if row is None else dict(row.json)


def wait_for(check: Callable[[], bool], seconds: float = 5.0) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(0.02)
    raise AssertionError("gave up waiting")


def with_deps(api: Api, replacement: Deps) -> None:
    """Make the inline worker use `replacement` instead of the mock parser."""

    def worker(job_id: str, session_id: str, instruction: str, **_: Any) -> None:
        run_instruction_job(
            job_id,
            session_id=session_id,
            instruction=instruction,
            sessions=api.sessions,
            deps=replacement,
            queue=api.queue,
        )

    api.queue.instruction_hook = worker


def failing_deps(error: Exception) -> Deps:
    class Boom(Parser):
        def parse(self, instruction: str, context: Any) -> Any:
            raise error

    base = mock_deps()
    return Deps(route=base.route, parser=Boom(), decider=base.decider, parse_time=base.parse_time)


# --- a worker thread, for the cases where the job outlasts the wait -------------------------


@dataclass
class Slow:
    api: Api
    parser: GatedParser
    start: threading.Event  # the worker waits for this before it begins (open by default)
    threads: list[threading.Thread] = field(default_factory=list)

    def release(self) -> None:
        self.start.set()
        self.parser.gate.set()
        for thread in self.threads:
            thread.join(timeout=10)


def run_threaded(slow: Slow, replacement: Deps) -> None:
    api = slow.api

    def worker(job_id: str, session_id: str, instruction: str, **_: Any) -> None:
        def body() -> None:
            slow.start.wait(timeout=10)
            run_instruction_job(
                job_id,
                session_id=session_id,
                instruction=instruction,
                sessions=api.sessions,
                deps=replacement,
                queue=api.queue,
            )

        thread = threading.Thread(target=body, daemon=True)
        slow.threads.append(thread)
        thread.start()

    api.queue.instruction_hook = worker


@pytest.fixture
def slow(tmp_path: Path) -> Iterator[Slow]:
    generator = make_api(make_engine(f"sqlite:///{tmp_path / 'slow.db'}"))
    api = next(generator)
    replacement, parser = gated_deps()
    start = threading.Event()
    start.set()
    state = Slow(api, parser, start)
    run_threaded(state, replacement)
    app.dependency_overrides[deps.get_instruction_settings] = lambda: InstructionSettings(
        instruction_wait_s=WAIT_S
    )
    yield state
    state.release()
    next(generator, None)


def job_view(api: Api, job_id: str) -> dict[str, Any]:
    view: dict[str, Any] = api.client.get(f"{V1}/jobs/{job_id}").json()
    return view


# --- finished inside the wait: 200 and the full answer --------------------------------------


def test_a_quick_instruction_is_a_200_with_the_full_answer(api: Api) -> None:
    session_id = start_session(api)

    response = post(api, session_id)

    body = response.json()
    assert response.status_code == 200
    assert (
        body["status"] == "applied" and body["action"] == "edit" and body["render_job_id"] is None
    )
    assert body["summary"]  # the templated summary, as before


def create_second_session(api: Api) -> str:
    """A second session on the video the first one used."""
    with api.sessions() as db:
        return create_session(db, db.query(Video).one().id)


def test_the_answer_is_the_one_the_service_gives_directly(api: Api) -> None:
    first = start_session(api)
    second = create_second_session(api)

    over_http = post(api, first).json()
    direct = run_instruction(api.sessions, second, CUT, mock_deps()).model_dump(mode="json")

    assert {k: v for k, v in over_http.items() if k != "render_job_id"} == direct


def test_the_job_is_recorded_as_succeeded_with_the_answer_stored(api: Api) -> None:
    session_id = start_session(api)

    response = post(api, session_id)

    [job] = instruction_jobs(api)
    assert (job.status, job.progress, job.error_code) == ("done", 100, None)
    stored = stored_result(api, job.id)
    assert stored is not None and stored["status"] == "applied"
    assert {k: v for k, v in response.json().items()} == stored


def test_a_rejected_answer_is_still_a_200_and_a_succeeded_job(api: Api) -> None:
    session_id = start_session(api)

    response = post(api, session_id, "What is the weather today?")

    [job] = instruction_jobs(api)
    assert response.status_code == 200 and response.json()["status"] == "rejected"
    assert job.status == "done"  # a no is an answer, not a failure of the job


def test_an_outage_the_engine_reports_is_a_rejected_answer_not_a_failed_job(api: Api) -> None:
    session_id = start_session(api)
    with_deps(api, failing_deps(LanguageError("PROVIDER_UNAVAILABLE", "The model is down.")))

    response = post(api, session_id)

    assert response.status_code == 200
    assert (
        response.json()["status"] == "rejected"
        and response.json()["code"] == "PROVIDER_UNAVAILABLE"
    )
    assert instruction_jobs(api)[0].status == "done"


def test_a_typed_render_in_the_window_answers_200_with_the_render_job_and_location(
    api: Api,
) -> None:
    session_id = start_session(api)

    response = post(api, session_id, "render it")

    body = response.json()
    render_calls = api.queue.named("render_job")
    assert response.status_code == 200 and body["action"] == "render"
    assert body["render_job_id"] and len(render_calls) == 1
    assert response.headers["Location"] == f"{V1}/jobs/{body['render_job_id']}"
    [job] = instruction_jobs(api)
    assert (stored_result(api, job.id) or {})["render_job_id"] == body["render_job_id"]


def test_the_job_is_queued_with_the_session_the_text_the_timeout_and_the_correlation_id(
    api: Api,
) -> None:
    session_id = start_session(api)

    post(api, session_id, headers={"X-Correlation-Id": "ins-1"})

    [(func, args, kwargs)] = api.queue.instructions
    [job] = instruction_jobs(api)
    assert func is instruction_job and args == (job.id, session_id, CUT)
    assert kwargs["job_timeout"] == InstructionSettings().instruction_job_timeout_s
    assert kwargs["correlation_id"] == "ins-1"
    assert job.video_id  # the job says which video it is about, like every other job


def test_an_unknown_session_is_404_and_nothing_is_queued_or_created(api: Api) -> None:
    response = post(api, "no-such-session")

    assert response.status_code == 404 and error_of(response)["code"] == "NOT_FOUND"
    assert api.queue.instructions == [] and instruction_jobs(api) == []


@pytest.mark.parametrize("text", ["", "x" * 2001])
def test_an_empty_or_too_long_instruction_is_refused_before_a_job_exists(
    api: Api, text: str
) -> None:
    session_id = start_session(api)

    response = post(api, session_id, text)

    assert response.status_code == 422
    assert api.queue.instructions == [] and instruction_jobs(api) == []


# --- the wait itself ------------------------------------------------------------------------


def test_a_job_that_finishes_part_way_through_the_wait_is_still_a_200(slow: Slow) -> None:
    session_id = start_session(slow.api)
    app.dependency_overrides[deps.get_instruction_settings] = lambda: InstructionSettings(
        instruction_wait_s=1.5
    )
    threading.Timer(0.2, slow.parser.gate.set).start()  # the model answers 0.2 s in

    started = time.monotonic()
    response = post(slow.api, session_id)

    assert response.status_code == 200 and response.json()["status"] == "applied"
    assert 0.15 < time.monotonic() - started < 1.4  # it waited for it, and stopped at once


def test_the_route_waits_the_whole_budget_before_giving_up_and_no_longer(slow: Slow) -> None:
    session_id = start_session(slow.api)
    started = time.monotonic()

    response = post(slow.api, session_id)

    elapsed = time.monotonic() - started
    assert response.status_code == 202
    assert WAIT_S - 0.05 <= elapsed < WAIT_S + 1.0


# --- not finished in time: 202 and a job to poll --------------------------------------------


def test_a_slow_instruction_is_a_202_with_the_job_id_and_the_location(slow: Slow) -> None:
    session_id = start_session(slow.api)

    response = post(slow.api, session_id)

    [job] = instruction_jobs(slow.api)
    body = response.json()
    assert response.status_code == 202
    assert (body["job_id"], body["video_id"]) == (job.id, job.video_id)
    assert body["status"] in ("queued", "running")
    assert response.headers["Location"] == f"{V1}/jobs/{job.id}"
    wait_for(lambda: slow.parser.calls == 1)  # the model call is in flight, held at the gate


def test_the_polled_job_is_running_then_succeeded_with_the_answer_as_its_result(
    slow: Slow,
) -> None:
    session_id = start_session(slow.api)
    location = post(slow.api, session_id).headers["Location"]

    before = slow.api.client.get(location).json()
    assert before["status"] in ("queued", "running") and before["result"] is None
    assert before["links"] == {} and before["error"] is None

    slow.release()
    wait_for(lambda: slow.api.client.get(location).json()["status"] == "succeeded")
    after = slow.api.client.get(location).json()

    assert (after["kind"], after["progress"], after["error"]) == ("instruction", 100, None)
    assert after["result"]["status"] == "applied" and after["result"]["render_job_id"] is None
    assert after["links"] == {}


def test_the_late_answer_is_the_same_answer_the_fast_path_gives(slow: Slow) -> None:
    api = slow.api
    first = start_session(api)
    second = create_second_session(api)
    location = post(api, first).headers["Location"]
    slow.release()
    wait_for(lambda: api.client.get(location).json()["status"] == "succeeded")

    late = api.client.get(location).json()["result"]
    direct = run_instruction(api.sessions, second, CUT, mock_deps()).model_dump(mode="json")

    assert {k: v for k, v in late.items() if k != "render_job_id"} == direct


def test_a_slow_typed_render_starts_its_render_inside_the_job_and_says_so(slow: Slow) -> None:
    session_id = start_session(slow.api)
    slow.start.clear()  # the worker is busy elsewhere: the job sits queued past the wait

    response = post(slow.api, session_id, "render it")

    assert response.status_code == 202 and slow.api.queue.named("render_job") == []
    slow.release()
    location = response.headers["Location"]
    wait_for(lambda: slow.api.client.get(location).json()["status"] == "succeeded")
    result = slow.api.client.get(location).json()["result"]
    assert result["action"] == "render" and result["render_job_id"]
    assert len(slow.api.queue.named("render_job")) == 1
    assert slow.api.client.get(f"{V1}/jobs/{result['render_job_id']}").status_code == 200


def test_a_job_that_fails_after_a_202_shows_failed_with_the_registry_error(tmp_path: Path) -> None:
    generator = make_api(make_engine(f"sqlite:///{tmp_path / 'fail.db'}"))
    api = next(generator)
    try:
        replacement, parser = gated_deps(
            fail_with=MediaError("PROVIDER_UNAVAILABLE", "The model is down.", True)
        )
        state = Slow(api, parser, threading.Event())
        state.start.set()
        run_threaded(state, replacement)
        app.dependency_overrides[deps.get_instruction_settings] = lambda: InstructionSettings(
            instruction_wait_s=WAIT_S
        )
        session_id = start_session(api)
        location = post(api, session_id).headers["Location"]

        state.release()
        wait_for(lambda: api.client.get(location).json()["status"] == "failed")

        view = api.client.get(location).json()
        assert view["result"] is None
        assert (
            view["error"]["code"] == "PROVIDER_UNAVAILABLE" and view["error"]["retryable"] is True
        )
    finally:
        next(generator, None)


# --- failures inside the wait are the errors they always were -------------------------------


def test_a_failure_inside_the_wait_is_the_error_envelope_with_the_registry_status(
    api: Api,
) -> None:
    session_id = start_session(api)
    with_deps(api, failing_deps(MediaError("PROVIDER_UNAVAILABLE", "x", True)))

    response = post(api, session_id)

    error = error_of(response)
    assert response.status_code == ERRORS["PROVIDER_UNAVAILABLE"].status == 503
    assert error["code"] == "PROVIDER_UNAVAILABLE" and error["retryable"] is True
    assert instruction_jobs(api)[0].status == "failed"


def test_an_unexpected_exception_is_an_internal_error_and_its_text_is_not_shown(
    api: Api, lines: Lines
) -> None:
    session_id = start_session(api)
    with_deps(api, failing_deps(RuntimeError("the database at db.internal said no")))

    response = post(api, session_id)

    assert (
        response.status_code == 500 and error_of(response)["code"] == "INSTRUCTION_INTERNAL_ERROR"
    )
    assert "db.internal" not in response.text
    assert any("db.internal" in line.get("exception", "") for line in lines.all())  # in the log
    assert instruction_jobs(api)[0].error_code == "INSTRUCTION_INTERNAL_ERROR"


def test_a_job_stopped_by_the_queue_is_a_retryable_timeout(api: Api) -> None:
    session_id = start_session(api)
    with_deps(api, failing_deps(JobTimeoutException("took too long")))

    response = post(api, session_id)

    error = error_of(response)
    assert error["code"] == "INSTRUCTION_TIMEOUT" and error["retryable"] is True
    assert response.status_code == ERRORS["INSTRUCTION_TIMEOUT"].status


def test_the_new_codes_are_in_the_registry() -> None:
    assert ERRORS["INSTRUCTION_TIMEOUT"].retryable is True
    assert ERRORS["INSTRUCTION_INTERNAL_ERROR"].retryable is False


# --- idempotency holds on both paths --------------------------------------------------------


KEY = {"Idempotency-Key": "ins-key-1"}


def test_the_same_key_replays_the_200_answer_and_queues_one_job(api: Api) -> None:
    session_id = start_session(api)

    first = post(api, session_id, headers=KEY)
    again = post(api, session_id, headers=KEY)

    assert first.status_code == again.status_code == 200
    assert again.json() == first.json() and again.headers["Idempotent-Replayed"] == "true"
    assert len(api.queue.instructions) == 1 and len(instruction_jobs(api)) == 1


def test_the_same_key_replays_the_202_and_the_same_job_id_and_queues_one_job(slow: Slow) -> None:
    session_id = start_session(slow.api)

    first = post(slow.api, session_id, headers=KEY)
    again = post(slow.api, session_id, headers=KEY)

    assert first.status_code == again.status_code == 202
    assert again.json() == first.json() and again.headers["Location"] == first.headers["Location"]
    assert again.headers["Idempotent-Replayed"] == "true"
    assert len(slow.api.queue.instructions) == 1 and len(instruction_jobs(slow.api)) == 1
    slow.release()
    location = first.headers["Location"]
    wait_for(lambda: slow.api.client.get(location).json()["status"] == "succeeded")
    assert len(instruction_jobs(slow.api)) == 1  # the instruction was applied once


def test_a_failure_releases_the_key_so_a_retry_runs_again(api: Api) -> None:
    session_id = start_session(api)
    with_deps(api, failing_deps(RuntimeError("boom")))
    failed = post(api, session_id, headers=KEY)
    with_deps(api, mock_deps())  # the worker is fixed

    retry = post(api, session_id, headers=KEY)

    assert failed.status_code == 500 and retry.status_code == 200
    assert "Idempotent-Replayed" not in retry.headers and len(instruction_jobs(api)) == 2


# --- the job as every client sees it --------------------------------------------------------


def test_only_an_instruction_job_has_a_result(api: Api) -> None:
    session_id = start_session(api)
    post(api, session_id)
    [job] = instruction_jobs(api)
    render = make_job(api, kind="render", status="done", progress=100)

    assert job_view(api, job.id)["result"]["status"] == "applied"
    assert job_view(api, render)["result"] is None


def test_the_result_table_is_created_on_an_existing_database(api: Api) -> None:
    assert "job_results" in inspect(api.sessions.kw["bind"]).get_table_names()


def test_the_defaults_are_the_measured_wait_and_a_job_timeout_that_covers_the_model() -> None:
    settings = InstructionSettings()

    assert settings.instruction_wait_s == 1.8 and settings.instruction_job_timeout_s >= 120


# --- an optional callback_url, signed like every other job's ---------------------------------

HOOK = "https://hooks.example.com/instructions?token=urlsecret123"


def callback_row(api: Api, job_id: str) -> JobCallback | None:
    with api.sessions() as db:
        return db.get(JobCallback, job_id)


def test_an_instruction_can_ask_for_a_callback_and_the_delivery_waits_for_the_job(api: Api) -> None:
    session_id = start_session(api)

    response = api.client.post(
        f"{V1}/sessions/{session_id}/instructions", json={"instruction": CUT, "callback_url": HOOK}
    )

    [job] = instruction_jobs(api)
    stored = callback_row(api, job.id)
    assert response.status_code == 200 and stored is not None
    assert (stored.url, stored.state, stored.attempts) == (HOOK, "pending", 0)
    [(_, args, kwargs)] = api.queue.named("callback_job")
    assert args == (job.id,)
    waits_for = kwargs["depends_on"]  # RQ's Dependency on the instruction job, "even if it failed"
    assert waits_for.dependencies == ["rq-instruction-1"] and waits_for.allow_failure is True
    assert kwargs["job_timeout"] > 0


def test_every_keyword_the_instruction_callback_gives_the_queue_is_one_rq_takes(api: Api) -> None:
    session_id = start_session(api)
    api.client.post(
        f"{V1}/sessions/{session_id}/instructions", json={"instruction": CUT, "callback_url": HOOK}
    )
    [(func, args, kwargs)] = api.queue.named("callback_job")

    parsed = Queue.parse_args(func, *args, **kwargs)

    import inspect

    from app.jobs.callbacks import callback_job

    inspect.signature(callback_job).bind(*parsed.args, **parsed.kwargs)  # TypeError if one leaks
    assert parsed.depends_on is not None


def test_the_callback_body_is_the_job_view_with_the_answer_and_the_signature_verifies(
    api: Api,
) -> None:
    session_id = start_session(api)
    api.client.post(
        f"{V1}/sessions/{session_id}/instructions", json={"instruction": CUT, "callback_url": HOOK}
    )
    [job] = instruction_jobs(api)
    sender = Sender([200])

    state = deliver(
        job.id,
        session_factory=api.sessions,
        store=api.store,
        settings=callback_settings(),
        resolver=resolves_to(PUBLIC),
        opener=sender,
        sleep=lambda _: None,
    )

    [sent] = sender.sent
    body = json.loads(sent.body)
    assert state == "delivered" and set(body) == set(JobView.model_fields)
    assert (body["kind"], body["status"]) == ("instruction", "succeeded")
    assert body["result"]["status"] == "applied" and body["result"]["render_job_id"] is None
    assert verify(sent.body, sent.headers[SIGNATURE_HEADER], CALLBACK_KEY)
    assert body == job_view(api, job.id)  # the same JSON a poll of the job returns


def test_a_callback_for_a_slow_instruction_is_not_sent_until_the_job_has_ended(slow: Slow) -> None:
    api = slow.api
    session_id = start_session(api)
    response = api.client.post(
        f"{V1}/sessions/{session_id}/instructions", json={"instruction": CUT, "callback_url": HOOK}
    )
    [job] = instruction_jobs(api)
    sender = Sender([200])

    def attempt() -> str:
        return deliver(
            job.id,
            session_factory=api.sessions,
            store=api.store,
            settings=callback_settings(),
            resolver=resolves_to(PUBLIC),
            opener=sender,
            sleep=lambda _: None,
        )

    early = attempt()  # the job is still running behind its gate
    slow.release()
    wait_for(lambda: job_view(api, job.id)["status"] == "succeeded")
    late = attempt()

    assert response.status_code == 202 and early == "pending"
    assert late == "delivered" and len(sender.sent) == 1
    assert json.loads(sender.sent[0].body)["result"]["status"] == "applied"


@pytest.mark.parametrize(
    "url", ["ftp://example.com/x", "http://127.0.0.1/x", "http://localhost/x", "not a url"]
)
def test_a_callback_url_that_is_not_allowed_is_refused_before_any_job_exists(
    api: Api, url: str
) -> None:
    session_id = start_session(api)

    response = api.client.post(
        f"{V1}/sessions/{session_id}/instructions", json={"instruction": CUT, "callback_url": url}
    )

    assert response.status_code == 422 and error_of(response)["code"] == "URL_NOT_ALLOWED"
    assert instruction_jobs(api) == [] and api.queue.instructions == []


def test_asking_for_a_callback_when_the_server_has_no_key_is_refused(api: Api) -> None:
    from pydantic import SecretStr

    from app.jobs.callbacks import CallbackSettings

    app.dependency_overrides[deps.get_callback_settings] = lambda: CallbackSettings(
        callback_hmac_key=SecretStr("")
    )
    session_id = start_session(api)

    response = api.client.post(
        f"{V1}/sessions/{session_id}/instructions", json={"instruction": CUT, "callback_url": HOOK}
    )

    assert response.status_code == 422 and error_of(response)["code"] == "VALIDATION_FAILED"
    assert instruction_jobs(api) == []


def test_the_same_key_with_a_callback_replays_and_registers_one_callback(api: Api) -> None:
    session_id = start_session(api)
    body = {"instruction": CUT, "callback_url": HOOK}
    url = f"{V1}/sessions/{session_id}/instructions"

    first = api.client.post(url, json=body, headers=KEY)
    again = api.client.post(url, json=body, headers=KEY)

    assert again.status_code == first.status_code == 200 and again.json() == first.json()
    assert len(api.queue.named("callback_job")) == 1 and len(instruction_jobs(api)) == 1


def test_the_callback_url_is_never_in_an_answer(api: Api) -> None:
    session_id = start_session(api)

    response = api.client.post(
        f"{V1}/sessions/{session_id}/instructions", json={"instruction": CUT, "callback_url": HOOK}
    )

    assert "urlsecret123" not in response.text
