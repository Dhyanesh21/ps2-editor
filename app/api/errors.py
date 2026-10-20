"""Every error leaves the API as {"error": {"code", "message", "retryable", "details"}} (I5).

`ERRORS` is the one table of error codes: HTTP status, whether to retry, and the message a
person reads. The message is written here, never taken from an exception: a StorageError's text
holds storage keys, and a bare `str(error)` can hold anything. A job that failed shows the same
four fields, built from the same table, so a user meets one shape wherever the error appears.
"""

import logging
from dataclasses import dataclass
from typing import Any

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.schemas import ErrorBody
from app.engine.history import HistoryError
from app.engine.replay import ReplayError
from app.engine.timemap import TimeMapError
from app.engine.validator import LanguageError
from app.jobs.errors import ServiceError
from app.media.errors import MediaError
from app.storage.base import StorageError

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class ErrorSpec:
    status: int
    retryable: bool | None  # None: decided by the code that raised it (URL_FETCH_FAILED)
    message: str


ERRORS: dict[str, ErrorSpec] = {
    # history, replay, time mapping: an instruction that cannot be carried out
    "NOTHING_TO_UNDO": ErrorSpec(409, False, "There is nothing left to undo."),
    "NOTHING_TO_REDO": ErrorSpec(409, False, "There is nothing to redo."),
    "UNKNOWN_GROUP": ErrorSpec(404, False, "That edit is not in the history."),
    "GROUP_STATE_UNCHANGED": ErrorSpec(409, False, "That edit is already in the state asked for."),
    "UNKNOWN_WORD": ErrorSpec(422, False, "A word named in the edit is not in the transcript."),
    "REORDER_INTO_SELF": ErrorSpec(422, False, "A block cannot be moved to a place inside itself."),
    "UNRESOLVED_RELATIVE_SIZE": ErrorSpec(
        422, False, "A caption size was left as bigger or smaller."
    ),
    "OUT_OF_RANGE": ErrorSpec(422, False, "That time is outside the video."),
    # language: what the instruction asks for
    "NOTHING_TO_TARGET": ErrorSpec(
        422, False, "The instruction does not point at anything to change."
    ),
    "UNSUPPORTED": ErrorSpec(422, False, "That kind of edit is not supported yet."),
    "SPEED_OUT_OF_LIMITS": ErrorSpec(422, False, "A speed must be between 0.25x and 4x."),
    "WORDS_NOT_IN_EDIT": ErrorSpec(422, False, "Those words were only said in parts already cut."),
    "NOT_AN_EDIT": ErrorSpec(422, False, "That is not an editing instruction."),
    "WOULD_REMOVE_EVERYTHING": ErrorSpec(422, False, "That would leave no video."),
    "CONFLICTS_WITH_EDIT": ErrorSpec(409, False, "That conflicts with an edit already made."),
    "ALREADY_AUTO_CAPTIONED": ErrorSpec(409, False, "The video already has auto captions."),
    "ANSWER_NOT_UNDERSTOOD": ErrorSpec(422, False, "The answer did not match any of the options."),
    "CANCELLED": ErrorSpec(409, False, "The edit was cancelled and nothing was changed."),
    "PARSE_FAILED": ErrorSpec(502, False, "The instruction could not be read. Try rephrasing it."),
    "PROVIDER_UNAVAILABLE": ErrorSpec(
        503, True, "The language service is not available right now."
    ),
    "LLM_REQUEST_REJECTED": ErrorSpec(
        502,
        False,
        "The language service refused our request: a problem on our side, not an outage.",
    ),
    # media and speech to text
    "NO_AUDIO_TRACK": ErrorSpec(422, False, "The video has no sound to transcribe."),
    "UNREADABLE_MEDIA": ErrorSpec(422, False, "The file could not be read as a video."),
    "MEDIA_TOOL_FAILED": ErrorSpec(503, True, "The video tools failed. Try again later."),
    "STT_PROVIDER_UNAVAILABLE": ErrorSpec(
        503, True, "The speech service is not available right now."
    ),
    "STT_AUTH_FAILED": ErrorSpec(502, False, "The speech service refused our credentials."),
    "STT_BAD_RESPONSE": ErrorSpec(502, False, "The speech service gave an answer we cannot use."),
    "NO_SPEECH_DETECTED": ErrorSpec(422, False, "No speech was found in the video."),
    "RENDER_SYNC_FAILED": ErrorSpec(500, False, "The finished video did not match its timeline."),
    # storage
    "STORAGE_NOT_FOUND": ErrorSpec(404, False, "A stored file could not be found."),
    "STORAGE_UNAVAILABLE": ErrorSpec(503, True, "File storage is not available right now."),
    "STORAGE_ACCESS_DENIED": ErrorSpec(503, False, "File storage refused our access."),
    # jobs
    "INTAKE_TIMEOUT": ErrorSpec(504, True, "Processing the upload took too long. Try again."),
    "INTAKE_INTERNAL_ERROR": ErrorSpec(500, False, "Processing the upload failed unexpectedly."),
    "RENDER_TIMEOUT": ErrorSpec(504, True, "The render took too long. Try again."),
    "INSTRUCTION_TIMEOUT": ErrorSpec(
        504, True, "Working out that instruction took too long. Try again."
    ),
    "INSTRUCTION_INTERNAL_ERROR": ErrorSpec(500, False, "The instruction failed unexpectedly."),
    "RENDER_INTERNAL_ERROR": ErrorSpec(500, False, "The render failed unexpectedly."),
    # the API itself
    "NOT_FOUND": ErrorSpec(404, False, "That video, session or job does not exist."),
    "METHOD_NOT_ALLOWED": ErrorSpec(405, False, "That method is not allowed on this path."),
    "VIDEO_NOT_READY": ErrorSpec(409, False, "The video is not ready to edit yet."),
    "VALIDATION_FAILED": ErrorSpec(422, False, "The request is not valid."),
    "URL_NOT_ALLOWED": ErrorSpec(422, False, "That URL is not allowed."),
    "URL_FETCH_FAILED": ErrorSpec(502, None, "The file could not be downloaded from that URL."),
    "PAYLOAD_TOO_LARGE": ErrorSpec(413, False, "The request is larger than the allowed size."),
    "TIMELINE_SOURCE_MISMATCH": ErrorSpec(409, False, "The timeline was made from another video."),
    "IDEMPOTENCY_KEY_REUSED": ErrorSpec(
        422, False, "That Idempotency-Key was used for another request."
    ),
    "IDEMPOTENCY_IN_PROGRESS": ErrorSpec(
        409, True, "A request with that Idempotency-Key is still running."
    ),
    "NOT_READY": ErrorSpec(503, True, "The service is not ready yet. Try again shortly."),
    "UNAUTHORIZED": ErrorSpec(401, False, "A valid API token is required."),
    "RATE_LIMITED": ErrorSpec(429, True, "Too many requests. Wait a moment and try again."),
    "INTERNAL_ERROR": ErrorSpec(500, False, "Something went wrong on our side."),
}

# Reported inside a timeline, manifest or answer. Never an error response, but in the README.
WARNING_CODES = frozenset(
    {
        "STYLE_TARGET_MISSING",
        "SUB_FRAME_SEGMENT_DROPPED",
        "CAPTION_HIDDEN",
        "TIME_BASIS_SHARED",
        "FILLER_NEXT_TO_BLEEP",
        "FILLER_TOO_SHORT",
        "PAUSE_PROTECTED",
        "PAUSE_ALREADY_SHORTENED",
        "VFR_NORMALISED",
        "AUDIO_OFFSET_ALIGNED",
        "WORD_TIMING_CLAMPED",
        "LOW_CONFIDENCE_WORD",
        "OVERLAPPING_SPEECH",
        "POSSIBLE_LABEL_SWAP",
        "CAPTION_COLOR_UNKNOWN",
        "RIGHTS_NOT_DECLARED",
    }
)


class ApiError(Exception):
    """An error the routes raise. Message and retryable default to the registry's."""

    def __init__(
        self,
        code: str,
        message: str | None = None,
        *,
        retryable: bool | None = None,
        details: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(code)
        self.code = code
        self.message = message
        self.retryable = retryable
        self.details = details or {}
        self.headers = headers or {}  # WWW-Authenticate on a 401, Retry-After on a 429


def error_body(
    code: str,
    message: str | None = None,
    retryable: bool | None = None,
    details: dict[str, Any] | None = None,
) -> tuple[int, ErrorBody]:
    """(HTTP status, body) for a code. A code the registry lacks is an INTERNAL_ERROR: a made-up
    code or status would be a promise the README does not keep."""
    spec = ERRORS.get(code)
    if spec is None:
        log.error("error code %r is not in the registry", code)
        code, message, retryable, details = "INTERNAL_ERROR", None, None, None
        spec = ERRORS[code]
    chosen = spec.retryable if spec.retryable is not None else bool(retryable)
    return spec.status, ErrorBody(
        code=code, message=message or spec.message, retryable=chosen, details=details or {}
    )


def respond(
    code: str,
    message: str | None = None,
    retryable: bool | None = None,
    details: dict[str, Any] | None = None,
) -> JSONResponse:
    status, body = error_body(code, message, retryable, details)
    return JSONResponse(status_code=status, content={"error": body.model_dump()})


def install_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api(request: Request, error: ApiError) -> JSONResponse:
        reply = respond(error.code, error.message, error.retryable, error.details)
        for name, value in error.headers.items():
            reply.headers[name] = value
        return reply

    @app.exception_handler(ServiceError)
    async def _service(request: Request, error: ServiceError) -> JSONResponse:
        return respond(error.code, error.message, None, error.details)

    @app.exception_handler(MediaError)
    async def _media(request: Request, error: MediaError) -> JSONResponse:
        return respond(error.code, error.message, error.retryable)

    @app.exception_handler(LanguageError)
    async def _language(request: Request, error: LanguageError) -> JSONResponse:
        return respond(error.code, error.message)

    # These carry only a code, or a code and text that may hold keys: the registry's words are used.
    for plain in (HistoryError, ReplayError, TimeMapError, StorageError):

        async def _plain(request: Request, error: Any) -> JSONResponse:
            return respond(error.code)

        app.add_exception_handler(plain, _plain)

    @app.exception_handler(StarletteHTTPException)
    async def _http(request: Request, error: StarletteHTTPException) -> JSONResponse:
        """What the framework raises itself: an unknown path, a wrong method, an unreadable body."""
        if error.status_code == 404:
            reply = respond("NOT_FOUND", "No such route", details={"resource": "route"})
        elif error.status_code == 405:
            reply = respond("METHOD_NOT_ALLOWED")
        elif error.status_code == 400:
            reply = respond("VALIDATION_FAILED", "The request could not be read")
        else:  # nothing else is expected: say so in the log, show only the generic error
            log.warning("unmapped HTTP error %s", error.status_code)
            reply = respond("INTERNAL_ERROR")
        for name, value in (error.headers or {}).items():  # 405 carries Allow
            reply.headers[name] = value
        return reply

    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, error: RequestValidationError) -> JSONResponse:
        found = [
            {"where": ".".join(str(p) for p in e["loc"]), "message": e["msg"]}
            for e in jsonable_encoder(error.errors())
        ]
        return respond("VALIDATION_FAILED", "The request is not valid", details={"errors": found})
