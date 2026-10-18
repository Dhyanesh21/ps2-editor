"""The v1 routes. Thin on purpose: each one calls app.jobs and shapes the answer."""

import json
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, Response
from fastapi.concurrency import run_in_threadpool
from rq import Queue
from sqlalchemy.orm import Session, sessionmaker
from starlette.datastructures import UploadFile  # what request.form() returns

from app.api.deps import (
    db_session,
    get_api_settings,
    get_editing_deps,
    get_queue,
    get_sessions,
)
from app.api.errors import ApiError
from app.api.schemas import (
    PUBLIC_STATUS,
    InstructionAnswer,
    InstructionBody,
    JobAccepted,
    JobError,
    JobView,
    RenderBody,
    SessionCreate,
    SessionCreated,
)
from app.api.settings import ApiSettings
from app.api.storage_deps import require_store
from app.db import Job
from app.engine.apply import Deps
from app.engine.history import History
from app.engine.models import Timeline
from app.jobs.fetch import submit_url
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
from app.jobs.status import render_links
from app.storage.base import ObjectStore

PREFIX = "/api/v1"
router = APIRouter(prefix=PREFIX)

Db = Annotated[Session, Depends(db_session)]
Store = Annotated[ObjectStore, Depends(require_store)]
Settings = Annotated[ApiSettings, Depends(get_api_settings)]
Jobs = Annotated[Queue, Depends(get_queue)]


def _invalid(message: str) -> ApiError:
    return ApiError("VALIDATION_FAILED", message)


def _accepted(db: Session, job_id: str, response: Response) -> JobAccepted:
    job = db.get(Job, job_id)
    assert job is not None
    response.headers["Location"] = f"{PREFIX}/jobs/{job_id}"
    return JobAccepted(job_id=job_id, status=PUBLIC_STATUS[job.status], video_id=job.video_id)


async def _read_input(request: Request, settings: ApiSettings) -> tuple[bytes | None, str | None]:
    """The upload's bytes or the URL, never both. The body-size middleware has already refused
    anything past the limit while it streamed; the exact file size is checked here."""
    kind = request.headers.get("content-type", "")
    data: bytes | None = None
    url: str | None = None
    if kind.startswith("multipart/form-data"):
        form = await request.form()
        file = form.get("file")
        if isinstance(file, UploadFile):
            if (file.size or 0) > settings.max_upload_bytes:
                raise ApiError("PAYLOAD_TOO_LARGE", "The upload is larger than the allowed size")
            data = await file.read()
        field = form.get("url")
        url = field if isinstance(field, str) else None
    else:
        try:
            body: Any = await request.json()
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise _invalid('Send a file, or JSON like {"url": ...}') from None
        if isinstance(body, dict) and isinstance(body.get("url"), str):
            url = body["url"]
    if data is not None and url is not None:
        raise _invalid("Send a file or a url, not both")
    if data is None and url is None:
        raise _invalid('Send a file, or JSON like {"url": ...}')
    if data is not None and not data:
        raise _invalid("The file is empty")
    return data, url


@router.post("/videos", status_code=202, response_model=JobAccepted)
async def post_video(
    request: Request,
    response: Response,
    db: Db,
    store: Store,
    queue: Jobs,
    settings: Settings,
) -> JobAccepted:
    data, url = await _read_input(request, settings)

    def accept() -> JobAccepted:
        if data is not None:
            _, job_id = submit_upload(db, store, data, queue)
        else:
            assert url is not None
            job_id = submit_url(db, url, queue)
        return _accepted(db, job_id, response)

    return await run_in_threadpool(accept)


@router.get("/jobs/{job_id}", response_model=JobView)
def get_job(job_id: str, db: Db, store: Store, settings: Settings) -> JobView:
    job = db.get(Job, job_id)
    if job is None:
        raise ServiceError("NOT_FOUND", "No such job", {"resource": "job", "id": job_id})
    succeeded = job.status == "done"
    links = (
        render_links(store, job.id, settings.result_link_expires_s)
        if succeeded and job.kind == "render"
        else {}
    )
    error = None
    if job.status == "failed":
        code = job.error_code or "UNKNOWN"
        message = f"The job failed with {code}: see the README error table"
        error = JobError(code=code, message=message, retryable=job.retryable)
    return JobView(
        job_id=job.id,
        kind=job.kind,
        status=PUBLIC_STATUS[job.status],
        progress=job.progress,
        video_id=job.video_id,
        links=links,
        error=error,
    )


@router.post("/sessions", status_code=201, response_model=SessionCreated)
def post_session(body: SessionCreate, db: Db) -> SessionCreated:
    return SessionCreated(session_id=create_session(db, body.video_id), video_id=body.video_id)


def _start_render(db: Session, queue: Queue, session_id: str, body: RenderBody) -> str:
    """Queue a render of the session's current timeline. -> job_id."""
    rights = RenderRights(source_licence=body.source_licence, source_consent=body.source_consent)
    request = render_request_for(db, session_id, body.preset, body.preview_720p, rights)
    return submit_render(db, request, queue)


@router.post("/sessions/{session_id}/instructions", response_model=InstructionAnswer)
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


@router.post("/sessions/{session_id}/render", status_code=202, response_model=JobAccepted)
def post_render(
    session_id: str,
    response: Response,
    db: Db,
    queue: Jobs,
    body: RenderBody | None = None,
) -> JobAccepted:
    return _accepted(db, _start_render(db, queue, session_id, body or RenderBody()), response)
