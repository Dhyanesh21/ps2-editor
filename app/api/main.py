import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from starlette.types import Scope

from app.api.body_limit import BodyLimitMiddleware
from app.api.deps import get_api_settings
from app.api.errors import install_handlers
from app.api.storage_deps import storage_lifespan
from app.api.v1 import PREFIX
from app.api.v1 import router as v1
from app.db import get_session_factory

log = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    try:
        get_session_factory()  # creates the tables on first use
    except Exception as error:  # noqa: BLE001 - like storage, never stop /health from answering
        log.error("database not ready: %s", type(error).__name__)
    async with storage_lifespan(app):
        yield


MULTIPART_SLACK = 64 * 1024  # a multipart body is the file plus its boundary and part headers


def upload_limit(scope: Scope) -> int | None:
    """Only the upload route takes a large body."""
    if scope["method"] == "POST" and scope["path"] == f"{PREFIX}/videos":
        return get_api_settings().max_upload_bytes + MULTIPART_SLACK
    return None


app = FastAPI(title="IncuBrix PS2 editor", lifespan=lifespan)
app.add_middleware(BodyLimitMiddleware, limit=upload_limit)
install_handlers(app)
app.include_router(v1)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
