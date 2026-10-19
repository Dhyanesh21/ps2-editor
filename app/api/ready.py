"""GET /ready: can this service do its work right now? (I8)

`/health` only says the process is up. `/ready` asks the three things every request path depends
on: Postgres (`SELECT 1`), Redis (`PING`) and storage (`ensure_bucket`). The checks run together,
each with its own time limit, so one hung dependency is reported as a timeout instead of holding
the probe. A failure is a 503 `NOT_READY` that names the checks that failed and nothing else: an
exception message can carry a connection string with a password, so only its type is logged.
"""

import logging
from collections.abc import Callable

import anyio
from fastapi import APIRouter, Request
from sqlalchemy import text

from app.api.deps import get_api_settings, get_ready_redis, get_sessions, resolve
from app.api.errors import ApiError
from app.api.schemas import ErrorResponse, ReadyBody
from app.storage import get_store

log = logging.getLogger(__name__)
router = APIRouter()


def _database(request: Request) -> None:
    sessions = resolve(request, get_sessions)
    with sessions() as db:
        db.execute(text("SELECT 1"))


def _redis(request: Request) -> None:
    if not resolve(request, get_ready_redis).ping():
        raise RuntimeError("Redis did not answer PING")


def _storage(request: Request) -> None:
    resolve(request, get_store).ensure_bucket()


CHECKS: dict[str, Callable[[Request], None]] = {
    "database": _database,
    "redis": _redis,
    "storage": _storage,
}


async def _run(
    name: str, check: Callable[[Request], None], request: Request, limit_s: float
) -> str:
    try:
        with anyio.fail_after(limit_s):
            # abandon_on_cancel: on a timeout stop waiting for the thread instead of joining it
            await anyio.to_thread.run_sync(check, request, abandon_on_cancel=True)
    except TimeoutError:
        log.warning("not ready: the %s check did not answer in %ss", name, limit_s)
        return "timeout"
    except Exception as error:  # noqa: BLE001 - any failure means not ready; only its type is logged
        log.warning("not ready: the %s check failed: %s", name, type(error).__name__)
        return "failed"
    return "ok"


@router.get(
    "/ready",
    response_model=ReadyBody,
    responses={503: {"model": ErrorResponse, "description": "A dependency is not answering."}},
)
async def ready(request: Request) -> ReadyBody:
    limit_s = resolve(request, get_api_settings).ready_timeout_s
    results: dict[str, str] = {}

    async def record(name: str, check: Callable[[Request], None]) -> None:
        results[name] = await _run(name, check, request, limit_s)

    async with anyio.create_task_group() as group:
        for name, check in CHECKS.items():
            group.start_soon(record, name, check)
    checks = {name: results[name] for name in CHECKS}  # a stable order for the answer
    if any(state != "ok" for state in checks.values()):
        raise ApiError("NOT_READY", details={"checks": checks})
    return ReadyBody.model_validate({"status": "ready", "checks": checks})
