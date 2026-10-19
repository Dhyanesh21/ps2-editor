"""Every instruction is a job (I3): the route waits a measured time, then answers 200 or 202.

`submit_instruction` records a Job and queues `instruction_job`; the worker runs
`run_instruction_job`, which applies the instruction exactly as `run_instruction` always did and
keeps the Answer in `job_results`. The route waits up to INSTRUCTION_WAIT_S for the job to end:
done in time means 200 with the Answer, otherwise 202 and the client polls `GET /jobs/{id}`,
where the Answer is the job's `result`. The typed `render` instruction starts its render here, in
the job, because after a 202 there is no request left to do it.

The engine is untouched: this calls `run_instruction`, which calls `apply_instruction`.
"""

import functools
import logging
import uuid
from typing import Any

from pydantic_settings import BaseSettings
from redis import Redis
from rq import Queue as RqQueue
from rq.timeouts import JobTimeoutException
from sqlalchemy.orm import Session, sessionmaker

from app.api.settings import ApiSettings
from app.db import Job, JobResult, get_session_factory
from app.decider import get_decider
from app.engine.apply import Deps
from app.jobs.errors import ServiceError
from app.jobs.intake import Queue, add_callback, enqueue_callback, queue_kwargs
from app.jobs.render import RenderRequest, RenderRights, submit_render
from app.jobs.sessions import render_request_for, require_session, run_instruction
from app.logs import bind, configure_logging
from app.media.config import MediaSettings
from app.media.embed import Embedder, get_embedder
from app.media.errors import MediaError
from app.parser import timeexpr
from app.parser.cache import DbParseCache
from app.parser.config import LlmSettings
from app.parser.llm import UsageMeter, get_parser
from app.parser.router import route

log = logging.getLogger(__name__)

TIMEOUT_ERROR = "INSTRUCTION_TIMEOUT"
INTERNAL_ERROR = "INSTRUCTION_INTERNAL_ERROR"
RENDER_PRESET: str = RenderRequest.model_fields[
    "preset"
].default  # what POST .../render defaults to


class InstructionSettings(BaseSettings):
    """Read from the environment only (INSTRUCTION_WAIT_S, INSTRUCTION_JOB_TIMEOUT_S)."""

    instruction_wait_s: float = 1.8  # how long the route waits for the job before answering 202
    instruction_job_timeout_s: int = 300  # RQ stops an instruction job after this many seconds


def editing_deps(meter: UsageMeter | None = None) -> Deps:
    """The real router, language-model parser (cached in the database) and decider, from env.
    `meter` counts the tokens their model calls use (I9)."""
    settings = LlmSettings()
    return Deps(
        route=route,
        parser=get_parser(settings, cache=DbParseCache(get_session_factory()), meter=meter),
        decider=get_decider(settings, meter=meter),
        parse_time=timeexpr.parse,
    )


@functools.cache
def topic_embedder() -> Embedder:
    """Loaded on the first instruction a worker runs, then kept: the ONNX model takes ~0.3 s."""
    return get_embedder(MediaSettings())


def submit_instruction(
    session: Session,
    session_id: str,
    instruction: str,
    queue: Queue,
    *,
    job_timeout_s: int | None = None,
    callback_url: str | None = None,
) -> str:
    """Check the session exists, record a job and queue it. -> job_id. NOT_FOUND creates nothing.

    With `callback_url` the caller is told when the job ends, by the same signed delivery every
    other job uses (the callback is queued to run once this job is over).
    """
    record = require_session(session, session_id)
    job = Job(id=str(uuid.uuid4()), kind="instruction", video_id=record.video_id)
    session.add(job)
    add_callback(session, job.id, callback_url)
    session.commit()  # the worker must be able to find the row
    timeout = job_timeout_s or InstructionSettings().instruction_job_timeout_s
    queued = queue.enqueue(
        instruction_job, job.id, session_id, instruction, **queue_kwargs(timeout)
    )
    if callback_url:
        enqueue_callback(queue, job.id, after=queued)
    return job.id


def load_result(session: Session, job_id: str) -> dict[str, Any] | None:
    row = session.get(JobResult, job_id)
    return None if row is None else dict(row.json)


def _classify(error: Exception) -> tuple[str, bool]:
    if isinstance(error, JobTimeoutException):  # the queue ran out of time; nothing was changed
        return TIMEOUT_ERROR, True
    if isinstance(error, MediaError):
        return error.code, error.retryable
    if isinstance(error, ServiceError):
        return error.code, False
    return INTERNAL_ERROR, False


def _start_render(session: Session, queue: Queue, session_id: str) -> str:
    """The render a typed "render" instruction asks for: the same defaults as POST .../render."""
    request = render_request_for(session, session_id, RENDER_PRESET, False, RenderRights())
    return submit_render(session, request, queue)


def run_instruction_job(
    job_id: str,
    *,
    session_id: str,
    instruction: str,
    sessions: "sessionmaker[Session]",
    deps: Deps,
    queue: Queue,
    correlation_id: str | None = None,
    usage: UsageMeter | None = None,
    embedder: Embedder | None = None,
) -> None:
    """The job body, with every dependency passed in so tests call it directly. `usage` is the
    meter inside `deps`' model clients; what it counted is added to the session."""
    with bind(correlation_id=correlation_id, job_id=job_id), sessions() as session:
        job = session.get(Job, job_id)
        if job is None:
            raise ValueError(f"unknown instruction job {job_id!r}")
        job.status = "running"
        session.commit()
        try:
            answer = run_instruction(
                sessions, session_id, instruction, deps, usage=usage, embedder=embedder
            )
            render_job_id = None
            if answer.status == "applied" and answer.action == "render":
                render_job_id = _start_render(session, queue, session_id)
            session.add(
                JobResult(
                    job_id=job_id,
                    json={**answer.model_dump(mode="json"), "render_job_id": render_job_id},
                )
            )
            job.status, job.progress = "done", 100
            session.commit()
        except Exception as error:
            code, retryable = _classify(error)
            if isinstance(error, MediaError | ServiceError | JobTimeoutException):
                log.warning("instruction job %s failed: %s (retryable=%s)", job_id, code, retryable)
            else:  # the job row keeps only the code, so the cause must be kept here
                log.exception("instruction job %s failed: %s", job_id, code)
            session.rollback()
            job.status, job.error_code, job.retryable = "failed", code, retryable
            session.commit()


def instruction_job(
    job_id: str, session_id: str, instruction: str, correlation_id: str | None = None
) -> None:
    """RQ entry point."""
    configure_logging()
    meter = UsageMeter()
    run_instruction_job(
        job_id,
        session_id=session_id,
        instruction=instruction,
        sessions=get_session_factory(),
        deps=editing_deps(meter),
        usage=meter,
        embedder=topic_embedder(),
        queue=RqQueue(connection=Redis.from_url(ApiSettings().redis_url)),
        correlation_id=correlation_id,
    )
