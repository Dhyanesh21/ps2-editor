"""Read a multipart upload in one pass: the file part goes straight into the spool (I3, ADR-0010).

Starlette's `request.form()` first writes the whole file to a temporary file of its own, and the
spool copy would then write it again: at 250 MiB those two writes took about 2 s together. Here
the parser's callbacks write the file part into a `SpoolWriter` (hashing it on the way), so the
body touches the disk once. The parser runs in a worker thread, in batches, so the event loop is
never blocked by disk writes. Text fields (url, callback_url) are kept, capped in size.
"""

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path

from python_multipart.exceptions import MultipartParseError
from python_multipart.multipart import MultipartParser, parse_options_header
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request

from app.api.errors import ApiError
from app.jobs.intake import Spooled, SpoolWriter, spool_dir

FILE_FIELD = "file"
MAX_FIELD_BYTES = 16 * 1024  # a URL or a callback URL; anything bigger is not one
BATCH_BYTES = 4 * 1024 * 1024  # how much body the parser is handed per trip to the thread


def _invalid(message: str) -> ApiError:
    return ApiError("VALIDATION_FAILED", message)


@dataclass
class Received:
    file: Spooled | None = None
    fields: dict[str, str] = field(default_factory=dict)


class _Form:
    """The parser's callbacks: where each part's bytes go."""

    def __init__(self, spool: Path) -> None:
        self.spool = spool
        self.received = Received()
        self.writer: SpoolWriter | None = None
        self.ended = False
        self._header_name = b""
        self._header_value = b""
        self._headers: dict[bytes, bytes] = {}
        self._field: str | None = None
        self._text = bytearray()

    def callbacks(self) -> dict[str, object]:
        return {
            "on_part_begin": self.part_begin,
            "on_header_field": self.header_field,
            "on_header_value": self.header_value,
            "on_header_end": self.header_end,
            "on_headers_finished": self.headers_finished,
            "on_part_data": self.part_data,
            "on_part_end": self.part_end,
            "on_end": self.end,
        }

    def part_begin(self) -> None:
        self._headers, self._field, self._text = {}, None, bytearray()

    def header_field(self, data: bytes, start: int, end: int) -> None:
        self._header_name += data[start:end]

    def header_value(self, data: bytes, start: int, end: int) -> None:
        self._header_value += data[start:end]

    def header_end(self) -> None:
        self._headers[self._header_name.lower()] = self._header_value
        self._header_name, self._header_value = b"", b""

    def headers_finished(self) -> None:
        _, options = parse_options_header(self._headers.get(b"content-disposition", b""))
        name = options.get(b"name", b"").decode("utf-8", "replace")
        if name == FILE_FIELD and b"filename" in options:
            if self.received.file is not None or self.writer is not None:
                raise _invalid("Send one file")
            self.writer = SpoolWriter(self.spool)
        else:
            self._field = name

    def part_data(self, data: bytes, start: int, end: int) -> None:
        if self.writer is not None:
            self.writer.write(data[start:end])
            return
        self._text += data[start:end]
        if len(self._text) > MAX_FIELD_BYTES:
            raise _invalid(f"The field '{self._field}' is too long")

    def part_end(self) -> None:
        if self.writer is not None:
            self.received.file = self.writer.finish()
            self.writer = None
        elif self._field:
            self.received.fields[self._field] = self._text.decode("utf-8", "replace")

    def end(self) -> None:
        self.ended = True

    def discard(self) -> None:
        """Nothing of a refused or broken upload may stay in the spool."""
        if self.writer is not None:
            self.writer.abort()
            self.writer = None
        if self.received.file is not None:
            self.received.file.path.unlink(missing_ok=True)
            self.received.file = None


async def receive_upload(chunks: AsyncIterator[bytes], content_type: str, spool: Path) -> Received:
    _, options = parse_options_header(content_type)
    boundary = options.get(b"boundary")
    if not boundary:
        raise _invalid("A multipart upload needs a boundary")
    form = _Form(spool)
    parser = MultipartParser(boundary, callbacks=form.callbacks())  # type: ignore[arg-type]
    batch = bytearray()
    try:
        async for chunk in chunks:
            batch += chunk
            if len(batch) >= BATCH_BYTES:
                await run_in_threadpool(parser.write, bytes(batch))
                batch.clear()
        if batch:
            await run_in_threadpool(parser.write, bytes(batch))
        parser.finalize()
        if not form.ended:
            raise _invalid("The upload ended before its last boundary")
    except MultipartParseError:
        form.discard()
        raise _invalid("The upload is not valid multipart/form-data") from None
    except BaseException:
        form.discard()
        raise
    return form.received


async def upload_of(request: Request) -> Received:
    """The request's multipart upload, read once: the idempotency layer (to compare attempts)
    and the route both need it, and the body can only be streamed one time."""
    found = getattr(request.state, "upload", None)
    if isinstance(found, Received):
        return found
    kind = request.headers.get("content-type", "")
    received = await receive_upload(request.stream(), kind, spool_dir())
    request.state.upload = received
    return received


def discard_upload(request: Request) -> None:
    """Remove the request's own spooled copy, when the route will not run for it (a replay)."""
    found = getattr(request.state, "upload", None)
    if isinstance(found, Received) and found.file is not None:
        found.file.path.unlink(missing_ok=True)
