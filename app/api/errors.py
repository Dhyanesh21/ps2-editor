"""Every error leaves the API as {"error": {"code", "message", "retryable", "details"}} (I5).

Routes and the job layer raise their own errors (ServiceError, MediaError, LanguageError); this
module is the one place that turns them into that shape.
"""

from typing import Any

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.engine.validator import LanguageError
from app.jobs.sessions import ServiceError
from app.media.errors import MediaError

STATUS: dict[str, int] = {
    "NOT_FOUND": 404,
    "VIDEO_NOT_READY": 409,
    "VALIDATION_FAILED": 422,
    "URL_NOT_ALLOWED": 422,
    "URL_FETCH_FAILED": 502,
    "PAYLOAD_TOO_LARGE": 413,
    "PROVIDER_UNAVAILABLE": 503,
}


class ApiError(Exception):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        retryable: bool = False,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.retryable = retryable
        self.details = details or {}


def envelope(
    status: int, code: str, message: str, retryable: bool, details: dict[str, Any]
) -> JSONResponse:
    body = {"error": {"code": code, "message": message, "retryable": retryable, "details": details}}
    return JSONResponse(status_code=status, content=body)


def install_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api(request: Request, error: ApiError) -> JSONResponse:
        status = STATUS.get(error.code, 400)
        return envelope(status, error.code, error.message, error.retryable, error.details)

    @app.exception_handler(ServiceError)
    async def _service(request: Request, error: ServiceError) -> JSONResponse:
        status = STATUS.get(error.code, 400)
        return envelope(status, error.code, error.message, False, error.details)

    @app.exception_handler(MediaError)
    async def _media(request: Request, error: MediaError) -> JSONResponse:
        status = STATUS.get(error.code, 422)
        return envelope(status, error.code, error.message, error.retryable, {})

    @app.exception_handler(LanguageError)
    async def _language(request: Request, error: LanguageError) -> JSONResponse:
        status = STATUS.get(error.code, 422)
        return envelope(status, error.code, error.message, error.code in STATUS, {})

    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, error: RequestValidationError) -> JSONResponse:
        found = [
            {"where": ".".join(str(p) for p in e["loc"]), "message": e["msg"]}
            for e in jsonable_encoder(error.errors())
        ]
        return envelope(
            422, "VALIDATION_FAILED", "The request is not valid", False, {"errors": found}
        )
