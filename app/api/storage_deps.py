"""Storage wiring at the API boundary (the engine never sees it).

Startup tries to create the bucket but never crashes the app, so `/health` stays a pure
liveness check. Routes that need storage depend on `require_store`, which retries the bucket
check while storage is down and answers 503 with the STORAGE_* code instead of hiding it.
"""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request

from app.storage import get_store
from app.storage.base import ObjectStore, StorageError

log = logging.getLogger(__name__)


def _check_bucket(app: FastAPI) -> None:
    try:
        get_store().ensure_bucket()
    except StorageError as error:
        app.state.storage_error = error.code
        log.error("storage not ready: %s", error.code)
    else:
        app.state.storage_error = None


@asynccontextmanager
async def storage_lifespan(app: FastAPI) -> AsyncIterator[None]:
    _check_bucket(app)
    yield


def require_store(request: Request) -> ObjectStore:
    app = request.app
    if getattr(app.state, "storage_error", None) is not None:
        _check_bucket(app)
        if app.state.storage_error is not None:
            raise HTTPException(status_code=503, detail={"code": app.state.storage_error})
    return get_store()
