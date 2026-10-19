"""HTTP for the runner: one small interface and a stdlib implementation, so no new dependency.

The runner only talks to a `Transport`; the tests give it a scripted one or the real app.
"""

import json
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Protocol

Body = tuple[bytes, str]  # (the bytes, their Content-Type)


class TransportError(Exception):
    """The server could not be reached at all (refused, timed out, DNS)."""


@dataclass(frozen=True)
class Reply:
    status: int
    headers: dict[str, str]  # names lower-cased
    body: Any  # the parsed JSON, or None when the reply was not JSON


class Transport(Protocol):
    def request(
        self, method: str, path: str, headers: dict[str, str], body: bytes | None = None
    ) -> Reply:
        """`path` is the API path ("/api/v1/..."); the transport adds the base URL and the token."""
        ...

    def fetch(self, url: str) -> bytes:
        """A result link (a presigned storage URL): fetched as is, never with our token."""
        ...


def json_body(payload: dict[str, Any]) -> Body:
    return json.dumps(payload).encode("utf-8"), "application/json"


def multipart_body(field: str, filename: str, data: bytes, content_type: str) -> Body:
    """One file field as multipart/form-data. The boundary is fixed: it only has to be absent
    from the file, and a bytes check makes sure it is."""
    boundary = "incubrix-runner-boundary-5f0c2a9e7d"
    assert boundary.encode() not in data, "the boundary occurs in the file"
    head = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="{field}"; filename="{filename}"\r\n'
        f"Content-Type: {content_type}\r\n\r\n"
    ).encode()
    tail = f"\r\n--{boundary}--\r\n".encode()
    return head + data + tail, f"multipart/form-data; boundary={boundary}"


def _parse(raw: bytes) -> Any:
    try:
        return json.loads(raw) if raw else None
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None


class UrllibTransport:
    def __init__(self, base_url: str, token: str, timeout_s: int = 600) -> None:
        if urllib.parse.urlparse(base_url).scheme not in ("http", "https"):
            raise ValueError("--base-url must be an http(s) URL")
        self._base = base_url.rstrip("/")
        self._token = token
        self._timeout_s = timeout_s

    def __repr__(self) -> str:  # never show the token
        return f"UrllibTransport(base_url={self._base!r})"

    def request(
        self, method: str, path: str, headers: dict[str, str], body: bytes | None = None
    ) -> Reply:
        sent = {"Authorization": f"Bearer {self._token}", **headers}
        request = urllib.request.Request(self._base + path, data=body, headers=sent, method=method)
        try:
            with urllib.request.urlopen(request, timeout=self._timeout_s) as response:
                status, found, raw = response.status, dict(response.headers), response.read()
        except urllib.error.HTTPError as error:  # a 4xx/5xx is an answer, not an outage
            status, found, raw = error.code, dict(error.headers), error.read()
        except OSError as error:  # refused, timed out, no such host
            raise TransportError(f"{method} {path}: {error}") from None
        return Reply(status, {k.lower(): v for k, v in found.items()}, _parse(raw))

    def fetch(self, url: str) -> bytes:
        try:
            with urllib.request.urlopen(url, timeout=self._timeout_s) as response:
                data: bytes = response.read()
                return data
        except OSError as error:
            raise TransportError(f"GET result link: {error}") from None
