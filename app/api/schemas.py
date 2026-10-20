"""Request and response bodies of the v1 API."""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, field_validator

from app.engine.models import Answer, TimelineWarning

# The database keeps `done`; the form (and so the API) says `succeeded`.
PUBLIC_STATUS = {"queued": "queued", "running": "running", "done": "succeeded", "failed": "failed"}


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class UrlBody(Body):
    url: str


class JobAccepted(BaseModel):
    job_id: str
    status: Literal["queued", "running", "succeeded", "failed"]
    video_id: str | None = None


class ErrorBody(BaseModel):
    """The inner part of every error: a failed request and a failed job show the same four fields."""

    code: str
    message: str
    retryable: bool
    details: dict[str, Any] = {}


class ErrorResponse(BaseModel):
    """What every error answer is: the four fields under one `error` key."""

    error: ErrorBody


class ReadyBody(BaseModel):
    status: Literal["ready"]
    checks: dict[str, Literal["ok", "failed", "timeout"]]


class InstructionAnswer(Answer):
    """The engine's Answer, plus the render job when the instruction was 'render'.

    The engine is pure and only says "Render requested."; the API starts the job. The three
    outcomes (applied, needs_clarification, rejected) are the Answer's own `status`, untouched.
    """

    render_job_id: str | None = None


class JobView(BaseModel):
    job_id: str
    kind: str
    status: Literal["queued", "running", "succeeded", "failed"]
    progress: int
    video_id: str | None
    links: dict[str, str]
    error: ErrorBody | None
    # An instruction job's answer once it has succeeded; every other job has none.
    result: InstructionAnswer | None = None


class SessionCreate(Body):
    video_id: str


class SessionCreated(BaseModel):
    session_id: str
    video_id: str
    # O1b/O1d: every finding about the transcript's data, shown once here. An instruction's
    # answer repeats only the ones its edit touches. Warnings only: nothing was changed.
    data_warnings: list[TimelineWarning] = []


class InstructionBody(Body):
    instruction: str
    callback_url: str | None = None  # told when the job ends, signed (see app/jobs/callbacks.py)

    @field_validator("instruction")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("say what to do")
        return value


class RenderBody(Body):
    preset: Literal["social", "podcast"] = "podcast"
    preview_720p: bool = False
    source_licence: str | None = None
    source_consent: str | None = None
    callback_url: str | None = None  # told when the render ends, signed (see app/jobs/callbacks.py)
