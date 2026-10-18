import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.storage_deps import storage_lifespan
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


app = FastAPI(title="IncuBrix PS2 editor", lifespan=lifespan)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
