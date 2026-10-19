"""openapi.yaml (I2): the contract, generated from the app and checked against it.

FastAPI writes most of the document from the routes. What it cannot see, because the code
reads it by hand, is declared here and on the routes: the Idempotency-Key header, the upload
body, and our error envelope in place of the framework's 422 shape.
"""

from typing import Any

import yaml
from fastapi import FastAPI

from app.api.schemas import ErrorResponse

ENVELOPE: dict[int | str, dict[str, Any]] = {
    401: {"model": ErrorResponse, "description": "The bearer token is missing or wrong."},
    422: {"model": ErrorResponse, "description": "The request is not valid."},
    429: {"model": ErrorResponse, "description": "Too many requests; see Retry-After."},
}

IDEMPOTENCY_KEY: dict[str, Any] = {
    "name": "Idempotency-Key",
    "in": "header",
    "required": False,
    "description": (
        "1 to 255 printable characters. The same key with the same request returns the first "
        "answer and never does the work twice (header Idempotent-Replayed: true). The same key "
        "with another request is 422 IDEMPOTENCY_KEY_REUSED; while the first is still running it "
        "is 409 IDEMPOTENCY_IN_PROGRESS."
    ),
    "schema": {"type": "string", "minLength": 1, "maxLength": 255},
}

_STRING = {"type": "string"}
UPLOAD_BODY: dict[str, Any] = {
    "required": True,
    "description": "A file or a URL, never both. Either way an optional callback_url is accepted.",
    "content": {
        "multipart/form-data": {
            "schema": {
                "type": "object",
                "properties": {
                    "file": {"type": "string", "format": "binary"},
                    "url": _STRING,
                    "callback_url": _STRING,
                },
            }
        },
        "application/json": {
            "schema": {
                "type": "object",
                "properties": {"url": _STRING, "callback_url": _STRING},
            }
        },
    },
}


def post_extras(**more: Any) -> dict[str, Any]:
    """`openapi_extra` for a POST route: it declares Idempotency-Key, plus anything else."""
    return {"parameters": [IDEMPOTENCY_KEY], **more}


def render_openapi(app: FastAPI) -> str:
    """The text of openapi.yaml for `app`: stable, so a diff shows only real changes."""
    return yaml.safe_dump(app.openapi(), sort_keys=False, allow_unicode=True, width=100)
