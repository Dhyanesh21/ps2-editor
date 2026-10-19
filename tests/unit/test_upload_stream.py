"""One pass from the request body into the spool (I3, ADR-0010).

The multipart file part is written straight into UPLOAD_SPOOL_DIR while it is hashed, so the
body touches the disk once; the text fields (url, callback_url) come back small and capped.
"""

import asyncio
import hashlib
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from app.api.errors import ApiError
from app.api.upload_stream import MAX_FIELD_BYTES, receive_upload
from runner.http import multipart_body

BOUNDARY = "b0undary-test-1234"
KIND = f"multipart/form-data; boundary={BOUNDARY}"


def form(*parts: tuple[str, str | None, bytes]) -> bytes:
    """(name, filename or None for a text field, bytes) -> a multipart body."""
    out = b""
    for name, filename, data in parts:
        disposition = f'form-data; name="{name}"' + (f'; filename="{filename}"' if filename else "")
        out += f"--{BOUNDARY}\r\nContent-Disposition: {disposition}\r\n".encode()
        if filename:
            out += b"Content-Type: video/mp4\r\n"
        out += b"\r\n" + data + b"\r\n"
    return out + f"--{BOUNDARY}--\r\n".encode()


async def chunked(body: bytes, size: int) -> AsyncIterator[bytes]:
    for start in range(0, len(body), size):
        yield body[start : start + size]


def receive(body: bytes, spool: Path, size: int = 65536, kind: str = KIND):  # type: ignore[no-untyped-def]
    return asyncio.run(receive_upload(chunked(body, size), kind, spool))


VIDEO = bytes(range(256)) * 400 + (f"--{BOUNDARY}"[:-1]).encode() * 3  # near-boundaries inside


@pytest.mark.parametrize("size", [1, 7, 4096, 1 << 20])
def test_the_file_part_lands_in_the_spool_byte_for_byte_whatever_the_chunking(
    upload_spool: Path, size: int
) -> None:
    received = receive(form(("file", "talk.mp4", VIDEO)), upload_spool, size)

    assert received.file is not None
    assert received.file.sha256 == hashlib.sha256(VIDEO).hexdigest()
    assert received.file.size == len(VIDEO)
    assert received.file.path.read_bytes() == VIDEO
    assert list(upload_spool.iterdir()) == [received.file.path]  # only its own file, no leftovers


def test_the_runner_s_own_upload_body_is_read(upload_spool: Path) -> None:
    body, kind = multipart_body("file", "clip.mp4", VIDEO, "video/mp4")
    received = receive(body, upload_spool, kind=kind)
    assert received.file is not None and received.file.path.read_bytes() == VIDEO


def test_text_fields_come_back_alongside_the_file(upload_spool: Path) -> None:
    body = form(
        ("callback_url", None, b"https://hooks.example/done"),
        ("file", "talk.mp4", VIDEO),
    )
    received = receive(body, upload_spool)
    assert received.fields == {"callback_url": "https://hooks.example/done"}
    assert received.file is not None


def test_a_form_with_only_a_url_has_no_file_and_leaves_the_spool_empty(upload_spool: Path) -> None:
    received = receive(form(("url", None, b"https://example.com/v.mp4")), upload_spool)
    assert received.file is None and received.fields == {"url": "https://example.com/v.mp4"}
    assert list(upload_spool.iterdir()) == []


def test_two_files_are_refused_and_nothing_is_left_in_the_spool(upload_spool: Path) -> None:
    body = form(("file", "a.mp4", VIDEO), ("file", "b.mp4", VIDEO + b"x"))
    with pytest.raises(ApiError) as error:
        receive(body, upload_spool)
    assert error.value.code == "VALIDATION_FAILED"
    assert list(upload_spool.iterdir()) == []


def test_a_body_that_breaks_off_leaves_nothing_in_the_spool(upload_spool: Path) -> None:
    class Gone(Exception):
        pass

    async def broken() -> AsyncIterator[bytes]:
        body = form(("file", "talk.mp4", VIDEO))
        yield body[: len(body) // 2]
        raise Gone

    with pytest.raises(Gone):
        asyncio.run(receive_upload(broken(), KIND, upload_spool))
    assert list(upload_spool.iterdir()) == []


@pytest.mark.parametrize("kind", ["multipart/form-data", "multipart/form-data; boundary="])
def test_a_multipart_body_without_a_boundary_is_refused(upload_spool: Path, kind: str) -> None:
    with pytest.raises(ApiError) as error:
        receive(form(("file", "talk.mp4", VIDEO)), upload_spool, kind=kind)
    assert error.value.code == "VALIDATION_FAILED"


def test_an_oversized_text_field_is_refused(upload_spool: Path) -> None:
    body = form(("url", None, b"x" * (MAX_FIELD_BYTES + 1)))
    with pytest.raises(ApiError) as error:
        receive(body, upload_spool)
    assert error.value.code == "VALIDATION_FAILED"
