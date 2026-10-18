"""Idempotency-Key on every POST (I4).

The key is claimed in Postgres before the route runs. The primary key (scope, key) is what makes
the claim safe with several API processes: only one INSERT can win. Then:

  same key, same request, finished   -> the stored answer again (the work is not done twice)
  same key, same request, running    -> 409 IDEMPOTENCY_IN_PROGRESS (retryable)
  same key, a different request      -> 422 IDEMPOTENCY_KEY_REUSED
  the route fails                    -> the claim is released, so a fixed request can run

Only a 2xx answer is kept. A claim whose request died stops blocking after IDEMPOTENCY_LOCK_S,
and a finished record stops replaying after IDEMPOTENCY_TTL_S.

A request is the method, the path with its query, and the body. A multipart body is compared by
its parts (a file by the hash of its content), because a client picks a new boundary string on
every attempt and the raw bytes would never match.
"""

import hashlib
import json
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Literal

from fastapi import Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from sqlalchemy import delete
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.datastructures import UploadFile

from app.api.deps import get_api_settings, get_sessions, resolve
from app.api.errors import ApiError
from app.api.settings import ApiSettings
from app.db import IdempotencyRecord

HEADER = "Idempotency-Key"
REPLAYED = "Idempotent-Replayed"
_KEY = re.compile(r"^[\x21\x23-\x5b\x5d-\x7e]{1,255}$")  # printable ASCII, no space, quote or \

clock: Callable[[], float] = time.time  # replaced in tests


@dataclass(frozen=True)
class Claim:
    kind: Literal["claimed", "replay", "in_progress", "reused"]
    record: IdempotencyRecord | None = None


def request_hash(method: str, target: str, body: bytes) -> str:
    body_digest = hashlib.sha256(body).hexdigest()
    return hashlib.sha256(f"{method}\n{target}\n{body_digest}".encode()).hexdigest()


def _decide(existing: IdempotencyRecord, wanted: str) -> Claim:
    if existing.request_hash != wanted:
        return Claim("reused")
    if existing.state == "done":
        return Claim("replay", existing)
    return Claim("in_progress")


def claim(db: Session, scope: str, key: str, wanted: str, settings: ApiSettings) -> Claim:
    now = clock()
    db.execute(delete(IdempotencyRecord).where(IdempotencyRecord.expires_at <= now))
    existing = db.get(IdempotencyRecord, (scope, key))
    if existing is not None:
        return _decide(existing, wanted)
    db.add(
        IdempotencyRecord(
            scope=scope,
            key=key,
            request_hash=wanted,
            state="in_progress",
            expires_at=now + settings.idempotency_lock_s,
        )
    )
    try:
        db.commit()
    except IntegrityError:  # another process claimed it between our read and our insert
        db.rollback()
        winner = db.get(IdempotencyRecord, (scope, key))
        if winner is None:  # it was released again already: let the caller try once more
            return Claim("in_progress")
        return _decide(winner, wanted)
    return Claim("claimed")


def finish(
    db: Session,
    scope: str,
    key: str,
    wanted: str,
    response: Response,
    settings: ApiSettings,
) -> None:
    record = db.get(IdempotencyRecord, (scope, key))
    if record is None or record.request_hash != wanted:
        return
    record.state = "done"
    record.status_code = response.status_code
    record.body = json.loads(bytes(response.body))
    record.location = response.headers.get("location")
    record.expires_at = clock() + settings.idempotency_ttl_s
    db.commit()


def release(db: Session, scope: str, key: str, wanted: str) -> None:
    db.execute(
        delete(IdempotencyRecord).where(
            IdempotencyRecord.scope == scope,
            IdempotencyRecord.key == key,
            IdempotencyRecord.request_hash == wanted,
            IdempotencyRecord.state == "in_progress",
        )
    )
    db.commit()


def replay(record: IdempotencyRecord) -> Response:
    headers = {REPLAYED: "true"}
    if record.location:
        headers["Location"] = record.location
    return JSONResponse(record.body, status_code=record.status_code or 200, headers=headers)


async def _content(request: Request) -> bytes:
    """What the request said, in a form that is the same on every attempt."""
    if request.headers.get("content-type", "").startswith("multipart/form-data"):
        form = await request.form()
        parts: list[Any] = []
        for name, value in form.multi_items():
            if isinstance(value, UploadFile):
                digest = hashlib.sha256()
                while chunk := await value.read(1024 * 1024):
                    digest.update(chunk)
                await value.seek(0)
                parts.append([name, "file", digest.hexdigest()])
            else:
                parts.append([name, "field", value])
        return json.dumps(sorted(parts)).encode()
    return await request.body()


def _check_key(key: str) -> None:
    if not _KEY.match(key):
        raise ApiError(
            "VALIDATION_FAILED",
            f"{HEADER} must be 1 to 255 printable characters with no spaces",
        )


class IdempotentRoute(APIRoute):
    """A route whose POSTs honour Idempotency-Key. Other methods, and POSTs without the header,
    run exactly as before."""

    def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
        original = super().get_route_handler()

        async def handler(request: Request) -> Response:
            key = request.headers.get(HEADER.lower())
            if request.method != "POST" or key is None:
                return await original(request)
            _check_key(key)
            scope = getattr(request.state, "caller", "")  # set by ProtectedRoute
            settings = resolve(request, get_api_settings)
            sessions = resolve(request, get_sessions)
            query = request.scope["query_string"].decode("latin-1")
            target = request.scope["path"] + (f"?{query}" if query else "")
            wanted = request_hash(request.method, target, await _content(request))

            def with_db(action: Callable[[Session], Any]) -> Any:
                with sessions() as db:
                    return action(db)

            claimed: Claim = await run_in_threadpool(
                with_db, lambda db: claim(db, scope, key, wanted, settings)
            )
            if claimed.kind == "reused":
                raise ApiError("IDEMPOTENCY_KEY_REUSED", details={"header": HEADER})
            if claimed.kind == "in_progress":
                raise ApiError("IDEMPOTENCY_IN_PROGRESS", details={"header": HEADER})
            if claimed.kind == "replay":
                assert claimed.record is not None
                return replay(claimed.record)
            try:
                response = await original(request)
            except BaseException:
                await run_in_threadpool(with_db, lambda db: release(db, scope, key, wanted))
                raise
            if 200 <= response.status_code < 300:
                await run_in_threadpool(
                    with_db, lambda db: finish(db, scope, key, wanted, response, settings)
                )
            else:
                await run_in_threadpool(with_db, lambda db: release(db, scope, key, wanted))
            return response

        return handler
