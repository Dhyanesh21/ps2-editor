"""The upload size guard (I7): refuse as soon as the limit is passed, not after the body is stored.

These tests call the ASGI app directly and count how many body chunks it pulled. A client library
would hide that: it reads a whole generator body before the app is even called.
"""

import asyncio
import json
from collections.abc import Iterator, MutableMapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI, Request
from sqlalchemy.orm import sessionmaker

from app.api import deps
from app.api.main import app as real_app
from app.api.storage_deps import require_store
from app.db import init_db, make_engine
from app.storage.memory import InMemoryObjectStore
from tests.fixtures.api import TOKEN, FakeQueue, FakeRedis

KIB = 1024
MIB = 1024 * KIB
CHUNK = 64 * KIB
Scope = MutableMapping[str, Any]


@dataclass
class Result:
    status: int
    body: bytes
    pulled: int  # body chunks the app asked for


def drive(
    app: Any,
    path: str,
    chunks: list[bytes],
    *,
    declare_length: bool,
    content_type: str = "application/octet-stream",
    method: str = "POST",
) -> Result:
    headers = [
        (b"content-type", content_type.encode()),
        (
            b"authorization",
            f"Bearer {TOKEN}".encode(),
        ),  # the real app needs it; small_app ignores it
    ]
    if declare_length:
        headers.append((b"content-length", str(sum(map(len, chunks))).encode()))
    scope: Scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": headers,
        "server": ("test", 80),
        "client": ("test", 1),
        "scheme": "http",
        "root_path": "",
    }
    pulled = 0
    status = 0
    out = bytearray()

    async def receive() -> dict[str, Any]:
        nonlocal pulled
        if pulled >= len(chunks):
            return {"type": "http.disconnect"}
        chunk = chunks[pulled]
        pulled += 1
        return {"type": "http.request", "body": chunk, "more_body": pulled < len(chunks)}

    async def send(message: dict[str, Any]) -> None:
        nonlocal status
        if message["type"] == "http.response.start":
            status = message["status"]
        elif message["type"] == "http.response.body":
            out.extend(message.get("body", b""))

    asyncio.run(app(scope, receive, send))
    return Result(status, bytes(out), pulled)


def multipart(size: int) -> tuple[list[bytes], str]:
    """A one-file multipart body of `size` payload bytes, cut into 64 KiB chunks."""
    head = b'--B\r\nContent-Disposition: form-data; name="file"; filename="a.mp4"\r\n\r\n'
    whole = head + b"x" * size + b"\r\n--B--\r\n"
    return [
        whole[i : i + CHUNK] for i in range(0, len(whole), CHUNK)
    ], "multipart/form-data; boundary=B"


def error_code(result: Result) -> str:
    return str(json.loads(result.body)["error"]["code"])


# --- the guard on its own -------------------------------------------------------------------


def small_app(cap: int) -> FastAPI:
    from app.api.body_limit import BodyLimitMiddleware

    app = FastAPI()
    app.add_middleware(
        BodyLimitMiddleware,
        limit=lambda scope: cap if scope["path"] in ("/upload", "/raw") else None,
    )

    @app.post("/upload")
    async def upload(request: Request) -> dict[str, int]:
        form = await request.form()
        file: Any = form["file"]
        return {"size": file.size}

    @app.post("/raw")
    async def raw(request: Request) -> dict[str, int]:
        return {"size": len(await request.body())}

    @app.post("/other")
    async def other(request: Request) -> dict[str, int]:
        return {"size": len(await request.body())}

    return app


def test_a_declared_length_over_the_limit_is_refused_before_any_body_is_read() -> None:
    chunks = [b"x" * CHUNK] * 80  # 5 MiB

    result = drive(small_app(4 * MIB), "/raw", chunks, declare_length=True)

    assert result.status == 413 and error_code(result) == "PAYLOAD_TOO_LARGE"
    assert result.pulled == 0


def test_a_chunked_body_with_no_length_is_cut_off_once_it_passes_the_limit() -> None:
    chunks = [b"x" * CHUNK] * 128  # 8 MiB, limit 4 MiB

    result = drive(small_app(4 * MIB), "/raw", chunks, declare_length=False)

    assert result.status == 413 and error_code(result) == "PAYLOAD_TOO_LARGE"
    assert json.loads(result.body)["error"]["retryable"] is False
    assert result.pulled <= 4 * MIB // CHUNK + 1  # stopped at the limit, not at the end


@pytest.mark.parametrize("declare_length", [True, False])
def test_the_limit_is_inclusive(declare_length: bool) -> None:
    app = small_app(1000)

    at_limit = drive(app, "/raw", [b"x" * 1000], declare_length=declare_length)
    over = drive(app, "/raw", [b"x" * 600, b"x" * 401], declare_length=declare_length)

    assert (at_limit.status, json.loads(at_limit.body)) == (200, {"size": 1000})
    assert over.status == 413


def test_a_body_within_the_limit_reaches_the_route_untouched() -> None:
    chunks, content_type = multipart(1 * MIB)

    result = drive(
        small_app(4 * MIB), "/upload", chunks, declare_length=False, content_type=content_type
    )

    assert (result.status, json.loads(result.body)) == (200, {"size": 1 * MIB})


def test_routes_the_guard_does_not_name_are_not_limited() -> None:
    chunks = [b"x" * CHUNK] * 128

    result = drive(small_app(1000), "/other", chunks, declare_length=False)

    assert result.status == 200 and json.loads(result.body) == {"size": 8 * MIB}


def test_a_refused_upload_leaves_no_temporary_file_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))  # Starlette's spool files go here
    chunks, content_type = multipart(8 * MIB)  # past 1 MiB the parser spools to disk

    result = drive(
        small_app(4 * MIB), "/upload", chunks, declare_length=False, content_type=content_type
    )

    assert result.status == 413
    assert list(tmp_path.iterdir()) == []


def test_an_accepted_upload_leaves_no_temporary_file_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    chunks, content_type = multipart(3 * MIB)

    result = drive(
        small_app(4 * MIB), "/upload", chunks, declare_length=False, content_type=content_type
    )

    assert result.status == 200
    assert list(tmp_path.iterdir()) == []


# --- wired into the real app ----------------------------------------------------------------


@pytest.fixture
def small_upload_limit(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """MAX_UPLOAD_BYTES=4096 on the real app, with fakes for what its routes depend on."""
    monkeypatch.setenv("MAX_UPLOAD_BYTES", "4096")
    monkeypatch.setenv("API_TOKEN", TOKEN)
    deps.get_api_settings.cache_clear()
    engine = make_engine("sqlite://")
    init_db(engine)
    real_app.dependency_overrides[deps.get_sessions] = lambda: sessionmaker(engine)
    real_app.dependency_overrides[deps.get_queue] = FakeQueue
    real_app.dependency_overrides[deps.get_rate_store] = FakeRedis
    real_app.dependency_overrides[require_store] = InMemoryObjectStore
    yield
    real_app.dependency_overrides.clear()
    deps.get_api_settings.cache_clear()


@pytest.mark.usefixtures("small_upload_limit")
def test_the_real_upload_route_stops_reading_once_the_limit_is_passed() -> None:
    chunks, content_type = multipart(8 * MIB)  # 128+ chunks; the limit allows about 4 KiB + slack

    result = drive(
        real_app, "/api/v1/videos", chunks, declare_length=False, content_type=content_type
    )

    assert result.status == 413 and error_code(result) == "PAYLOAD_TOO_LARGE"
    assert result.pulled < 5  # nowhere near the 129 chunks the client had to send


@pytest.mark.usefixtures("small_upload_limit")
def test_the_real_app_limits_only_the_upload_route() -> None:
    big = [b"{" + b" " * (CHUNK - 2) + b"}"] * 4  # 256 KiB of JSON, far over the 4 KiB cap

    other = drive(
        real_app,
        "/api/v1/sessions",
        big,
        declare_length=False,
        content_type="application/json",
    )
    get = drive(real_app, "/api/v1/jobs/none", [], declare_length=False, method="GET")

    assert other.status == 422  # refused as a bad request, never for its size
    assert get.status != 413


@pytest.mark.usefixtures("small_upload_limit")
def test_other_posts_have_their_own_small_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MAX_JSON_BYTES", str(128 * KIB))
    deps.get_api_settings.cache_clear()
    big = [b"{" + b" " * (CHUNK - 2) + b"}"] * 4  # 256 KiB of JSON

    result = drive(
        real_app, "/api/v1/sessions", big, declare_length=False, content_type="application/json"
    )

    assert result.status == 413 and error_code(result) == "PAYLOAD_TOO_LARGE"
    assert result.pulled <= 3  # stopped at the 128 KiB cap, not at the end


def test_the_json_cap_defaults_to_1_mib() -> None:
    from app.api.settings import ApiSettings

    assert ApiSettings().max_json_bytes == 1 * MIB
