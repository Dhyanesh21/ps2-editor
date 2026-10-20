"""The v1 routes. Thin on purpose: each one calls app.jobs and shapes the answer."""

import json
import time
from typing import Annotated, Any

import anyio
from fastapi import APIRouter, Depends, Request, Response, Security
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from rq import Queue
from sqlalchemy.orm import Session, sessionmaker

from app.api.auth import ProtectedRoute, bearer
from app.api.deps import (
    db_session,
    get_api_settings,
    get_callback_settings,
    get_instruction_settings,
    get_queue,
    get_sessions,
)
from app.api.errors import ApiError
from app.api.openapi import ENVELOPE, UPLOAD_BODY, post_extras
from app.api.schemas import (
    PUBLIC_STATUS,
    InstructionAnswer,
    InstructionBody,
    JobAccepted,
    JobView,
    RenderBody,
    SessionCreate,
    SessionCreated,
)
from app.api.settings import ApiSettings
from app.api.storage_deps import require_store
from app.api.upload_stream import upload_of
from app.api.view import job_view
from app.db import Job
from app.engine.history import History
from app.engine.models import Timeline
from app.jobs.callback_config import CallbackSettings
from app.jobs.fetch import check_url, submit_url
from app.jobs.instructions import InstructionSettings, load_result, submit_instruction
from app.jobs.intake import Spooled, submit_upload
from app.jobs.render import RenderRights, submit_render
from app.jobs.sessions import (
    ServiceError,
    create_session,
    data_warnings,
    get_history,
    get_timeline,
    render_request_for,
)
from app.storage.base import ObjectStore

PREFIX = "/api/v1"
MAX_CALLBACK_URL = 2048  # what the job_callbacks column holds
router = APIRouter(
    prefix=PREFIX,
    route_class=ProtectedRoute,
    dependencies=[Security(bearer)],
    responses=ENVELOPE,
)

Db = Annotated[Session, Depends(db_session)]
Store = Annotated[ObjectStore, Depends(require_store)]
Settings = Annotated[ApiSettings, Depends(get_api_settings)]
Jobs = Annotated[Queue, Depends(get_queue)]
Callbacks = Annotated[CallbackSettings, Depends(get_callback_settings)]


def _invalid(message: str) -> ApiError:
    return ApiError("VALIDATION_FAILED", message)


def _accepted(db: Session, job_id: str, response: Response) -> JobAccepted:
    job = db.get(Job, job_id)
    assert job is not None
    response.headers["Location"] = f"{PREFIX}/jobs/{job_id}"
    return JobAccepted(job_id=job_id, status=PUBLIC_STATUS[job.status], video_id=job.video_id)


def _callback(url: str | None, callbacks: CallbackSettings) -> str | None:
    """A callback URL we will accept, or None when none was asked for. Nothing is created yet."""
    if url is None:
        return None
    if len(url) > MAX_CALLBACK_URL:
        raise _invalid(f"callback_url can be at most {MAX_CALLBACK_URL} characters")
    if not callbacks.callback_hmac_key.get_secret_value():
        raise _invalid("Callbacks are not set up on this server")
    check_url(url)  # http(s) only, and not an address inside our network
    return url


async def _read_input(
    request: Request, settings: ApiSettings
) -> tuple[Spooled | None, str | None, str | None]:
    """(spooled upload, url, callback_url): a file or a URL, never both. The body-size middleware
    has already refused anything past the limit while it streamed; the exact size is checked here.
    A file goes from the body straight into the spool in one pass (ADR-0010)."""
    kind = request.headers.get("content-type", "")
    data: Spooled | None = None
    url: str | None = None
    callback_url: str | None = None
    if kind.startswith("multipart/form-data"):
        received = await upload_of(request)  # may already be read by the idempotency layer
        data = received.file
        # An empty box is no value: forms (the /docs page too) send every field, empty or not.
        url = received.fields.get("url") or None
        callback_url = received.fields.get("callback_url") or None
    else:
        try:
            body: Any = await request.json()
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise _invalid('Send a file, or JSON like {"url": ...}') from None
        if isinstance(body, dict) and isinstance(body.get("url"), str):
            url = body["url"]
        if isinstance(body, dict) and isinstance(body.get("callback_url"), str):
            callback_url = body["callback_url"]
    try:
        if data is not None and data.size > settings.max_upload_bytes:
            raise ApiError("PAYLOAD_TOO_LARGE", "The upload is larger than the allowed size")
        if data is not None and url is not None:
            raise _invalid("Send a file or a url, not both")
        if data is None and url is None:
            raise _invalid('Send a file, or JSON like {"url": ...}')
        if data is not None and not data.size:
            raise _invalid("The file is empty")
    except ApiError:
        _discard(data)
        raise
    return data, url, callback_url


def _discard(spooled: Spooled | None) -> None:
    """A refused upload must not wait in the spool for a job that will never come."""
    if spooled is not None:
        spooled.path.unlink(missing_ok=True)


@router.post(
    "/videos",
    status_code=202,
    response_model=JobAccepted,
    openapi_extra=post_extras(requestBody=UPLOAD_BODY),
)
async def post_video(
    request: Request,
    response: Response,
    db: Db,
    store: Store,  # not written here (ADR-0010), but no storage configured still refuses at once
    queue: Jobs,
    settings: Settings,
    callbacks: Callbacks,
) -> JobAccepted:
    data, url, asked = await _read_input(request, settings)

    def accept() -> JobAccepted:
        if data is not None:  # ADR-0010: in the spool now, stored by the intake job
            _, job_id = submit_upload(db, data, queue, callback_url=callback_url)
        else:
            assert url is not None
            job_id = submit_url(db, url, queue, callback_url=callback_url)
        return _accepted(db, job_id, response)

    try:
        callback_url = _callback(asked, callbacks)
        return await run_in_threadpool(accept)
    except BaseException:
        _discard(data)  # no job was queued for it (submit_upload commits and queues together)
        raise


@router.get("/jobs/{job_id}", response_model=JobView)
def get_job(job_id: str, db: Db, store: Store, settings: Settings) -> JobView:
    job = db.get(Job, job_id)
    if job is None:
        raise ServiceError("NOT_FOUND", "No such job", {"resource": "job", "id": job_id})
    return job_view(db, job, store, settings.result_link_expires_s)


@router.post(
    "/sessions", status_code=201, response_model=SessionCreated, openapi_extra=post_extras()
)
def post_session(body: SessionCreate, db: Db) -> SessionCreated:
    session_id = create_session(db, body.video_id)
    return SessionCreated(
        session_id=session_id, video_id=body.video_id, data_warnings=data_warnings(db, session_id)
    )


def _start_render(
    db: Session,
    queue: Queue,
    session_id: str,
    body: RenderBody,
    callback_url: str | None = None,
) -> str:
    """Queue a render of the session's current timeline. -> job_id."""
    rights = RenderRights(source_licence=body.source_licence, source_consent=body.source_consent)
    request = render_request_for(db, session_id, body.preset, body.preview_720p, rights)
    return submit_render(db, request, queue, callback_url=callback_url)


POLL_S = 0.05  # how often the route looks at the job while it waits


@router.post(
    "/sessions/{session_id}/instructions",
    response_model=InstructionAnswer,
    responses={
        202: {
            "model": JobAccepted,
            "description": (
                "The job did not end within INSTRUCTION_WAIT_S. Poll the job: its `result` is the "
                "answer this route would have returned."
            ),
            "headers": {
                "Location": {
                    "description": "The job to poll.",
                    "schema": {"type": "string"},
                }
            },
        }
    },
    openapi_extra=post_extras(),
)
async def post_instruction(
    session_id: str,
    body: InstructionBody,
    response: Response,
    db: Db,
    queue: Jobs,
    sessions: Annotated["sessionmaker[Session]", Depends(get_sessions)],
    settings: Settings,
    waits: Annotated[InstructionSettings, Depends(get_instruction_settings)],
    callbacks: Callbacks,
) -> Any:
    """Every instruction is a job; this waits for it a little. Done in time: 200 and the answer.
    Not done: 202 and the job, polled at GET /jobs/{job_id}. Failed in time: the same error."""
    if len(body.instruction) > settings.max_instruction_chars:
        raise _invalid(f"An instruction can be at most {settings.max_instruction_chars} characters")
    callback_url = _callback(body.callback_url, callbacks)
    job_id = await run_in_threadpool(
        lambda: submit_instruction(
            db, session_id, body.instruction, queue, callback_url=callback_url
        )
    )

    def look() -> tuple[str, str | None, bool, dict[str, Any] | None, str | None]:
        with sessions() as fresh:  # a new session each time: it must see what the worker committed
            job = fresh.get(Job, job_id)
            assert job is not None
            result = load_result(fresh, job_id) if job.status == "done" else None
            return job.status, job.error_code, job.retryable, result, job.video_id

    deadline = time.monotonic() + waits.instruction_wait_s
    while True:
        status, code, retryable, result, video_id = await run_in_threadpool(look)
        if status in ("done", "failed") or time.monotonic() >= deadline:
            break
        await anyio.sleep(POLL_S)
    if status == "failed":
        raise ApiError(code or "INSTRUCTION_INTERNAL_ERROR", retryable=retryable)
    if status == "done" and result is not None:
        if result.get("render_job_id"):
            response.headers["Location"] = f"{PREFIX}/jobs/{result['render_job_id']}"
        return InstructionAnswer.model_validate(result)
    accepted = JobAccepted(job_id=job_id, status=PUBLIC_STATUS[status], video_id=video_id)
    return JSONResponse(
        status_code=202,
        content=accepted.model_dump(mode="json"),
        headers={"Location": f"{PREFIX}/jobs/{job_id}"},
    )


@router.get("/sessions/{session_id}/timeline", response_model=Timeline)
def get_session_timeline(session_id: str, db: Db) -> Timeline:
    return get_timeline(db, session_id)


@router.get("/sessions/{session_id}/history", response_model=History)
def get_session_history(session_id: str, db: Db) -> History:
    return get_history(db, session_id)


@router.post(
    "/sessions/{session_id}/render",
    status_code=202,
    response_model=JobAccepted,
    openapi_extra=post_extras(),
)
def post_render(
    session_id: str,
    response: Response,
    db: Db,
    queue: Jobs,
    callbacks: Callbacks,
    body: RenderBody | None = None,
) -> JobAccepted:
    body = body or RenderBody()
    callback_url = _callback(body.callback_url, callbacks)
    return _accepted(db, _start_render(db, queue, session_id, body, callback_url), response)
