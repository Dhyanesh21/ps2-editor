"""The v1 routes. Thin on purpose: each one calls app.jobs and shapes the answer."""

import json
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, Response, Security
from fastapi.concurrency import run_in_threadpool
from rq import Queue
from sqlalchemy.orm import Session, sessionmaker
from starlette.datastructures import UploadFile  # what request.form() returns

from app.api.auth import ProtectedRoute, bearer
from app.api.deps import (
    db_session,
    get_api_settings,
    get_callback_settings,
    get_editing_deps,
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
from app.api.view import job_view
from app.db import Job
from app.engine.apply import Deps
from app.engine.history import History
from app.engine.models import Timeline
from app.jobs.callback_config import CallbackSettings
from app.jobs.fetch import check_url, submit_url
from app.jobs.intake import submit_upload
from app.jobs.render import RenderRights, submit_render
from app.jobs.sessions import (
    ServiceError,
    create_session,
    get_history,
    get_timeline,
    render_request_for,
    run_instruction,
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
) -> tuple[bytes | None, str | None, str | None]:
    """(upload bytes, url, callback_url): a file or a URL, never both. The body-size middleware
    has already refused anything past the limit while it streamed; the exact size is checked here."""
    kind = request.headers.get("content-type", "")
    data: bytes | None = None
    url: str | None = None
    callback_url: str | None = None
    if kind.startswith("multipart/form-data"):
        form = await request.form()
        file = form.get("file")
        if isinstance(file, UploadFile):
            if (file.size or 0) > settings.max_upload_bytes:
                raise ApiError("PAYLOAD_TOO_LARGE", "The upload is larger than the allowed size")
            data = await file.read()
        field = form.get("url")
        url = field if isinstance(field, str) else None
        found = form.get("callback_url")
        callback_url = found if isinstance(found, str) else None
    else:
        try:
            body: Any = await request.json()
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise _invalid('Send a file, or JSON like {"url": ...}') from None
        if isinstance(body, dict) and isinstance(body.get("url"), str):
            url = body["url"]
        if isinstance(body, dict) and isinstance(body.get("callback_url"), str):
            callback_url = body["callback_url"]
    if data is not None and url is not None:
        raise _invalid("Send a file or a url, not both")
    if data is None and url is None:
        raise _invalid('Send a file, or JSON like {"url": ...}')
    if data is not None and not data:
        raise _invalid("The file is empty")
    return data, url, callback_url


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
    store: Store,
    queue: Jobs,
    settings: Settings,
    callbacks: Callbacks,
) -> JobAccepted:
    data, url, asked = await _read_input(request, settings)
    callback_url = _callback(asked, callbacks)

    def accept() -> JobAccepted:
        if data is not None:
            _, job_id = submit_upload(db, store, data, queue, callback_url=callback_url)
        else:
            assert url is not None
            job_id = submit_url(db, url, queue, callback_url=callback_url)
        return _accepted(db, job_id, response)

    return await run_in_threadpool(accept)


@router.get("/jobs/{job_id}", response_model=JobView)
def get_job(job_id: str, db: Db, store: Store, settings: Settings) -> JobView:
    job = db.get(Job, job_id)
    if job is None:
        raise ServiceError("NOT_FOUND", "No such job", {"resource": "job", "id": job_id})
    return job_view(job, store, settings.result_link_expires_s)


@router.post(
    "/sessions", status_code=201, response_model=SessionCreated, openapi_extra=post_extras()
)
def post_session(body: SessionCreate, db: Db) -> SessionCreated:
    return SessionCreated(session_id=create_session(db, body.video_id), video_id=body.video_id)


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


@router.post(
    "/sessions/{session_id}/instructions",
    response_model=InstructionAnswer,
    openapi_extra=post_extras(),
)
def post_instruction(
    session_id: str,
    body: InstructionBody,
    response: Response,
    db: Db,
    queue: Jobs,
    sessions: Annotated["sessionmaker[Session]", Depends(get_sessions)],
    editing: Annotated[Deps, Depends(get_editing_deps)],
    settings: Settings,
) -> InstructionAnswer:
    if len(body.instruction) > settings.max_instruction_chars:
        raise _invalid(f"An instruction can be at most {settings.max_instruction_chars} characters")
    answer = run_instruction(sessions, session_id, body.instruction, editing)
    job_id = None
    if answer.status == "applied" and answer.action == "render":
        job_id = _start_render(db, queue, session_id, RenderBody())
        response.headers["Location"] = f"{PREFIX}/jobs/{job_id}"
    return InstructionAnswer.model_validate({**answer.model_dump(), "render_job_id": job_id})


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
