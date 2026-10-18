"""Files in by URL (I7): the job downloads, the route only checks the URL's shape.

A URL typed by a user must not make the worker reach our own network (cloud metadata at
169.254.169.254, Redis, Postgres, SeaweedFS). So the download is guarded in four ways:
  1. http and https only, no user:password in the URL;
  2. every address the name resolves to must be public (one private address refuses the name);
  3. the connection goes to the address we checked, not to the name, so the name cannot resolve
     differently a moment later (DNS rebinding); TLS and the Host header still use the name;
  4. redirects are followed by hand and each hop is checked again.
The size is capped while the body streams, whatever the server claims. The network pieces are
passed in (`resolver`, `opener`), so the tests never touch a real network.
"""

import hashlib
import http.client
import ipaddress
import logging
import socket
import ssl
import tempfile
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Protocol
from urllib.parse import urljoin, urlsplit

from pydantic_settings import BaseSettings
from rq.timeouts import JobTimeoutException
from sqlalchemy.orm import Session, sessionmaker

from app.db import Job, get_session_factory
from app.jobs.intake import (
    Queue,
    _classify,
    add_callback,
    claim_video,
    enqueue_callback,
    queue_kwargs,
    run_intake,
)
from app.logs import bind, configure_logging
from app.media.config import MediaSettings
from app.media.errors import MediaError
from app.media.stt import SttProvider, get_stt
from app.storage import get_store
from app.storage.base import ObjectStore, StorageError
from app.storage.sources import put_source

log = logging.getLogger(__name__)

CHUNK = 64 * 1024
REDIRECTS = {301, 302, 303, 307, 308}
RETRY_STATUS = {408, 425, 429}
USER_AGENT = "incubrix-ps2-fetch/1"


class FetchSettings(BaseSettings):
    """Read from the environment (URL_MAX_BYTES, URL_TIMEOUT_S, URL_MAX_REDIRECTS)."""

    url_max_bytes: int = 512 * 1024 * 1024  # the file is held in memory while it is stored
    url_timeout_s: int = 60  # per socket operation; the RQ job timeout bounds the whole fetch
    url_max_redirects: int = 3


class Response(Protocol):
    status: int

    def header(self, name: str) -> str | None: ...

    def read(self, size: int) -> bytes: ...

    def close(self) -> None: ...


Resolver = Callable[[str, int], list[str]]
Opener = Callable[[str, str, str, int, str, int], Response]


def _refused(why: str) -> MediaError:
    return MediaError("URL_NOT_ALLOWED", why, False)


def _literal(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """The address a host spells, if it spells one. `2130706433` and `0x7f.1` count: they are
    what a browser or libc would turn into 127.0.0.1, so they must not slip past as 'names'."""
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        pass
    try:
        return ipaddress.IPv4Address(socket.inet_aton(host))
    except OSError:
        return None


_GLOBAL_UNICAST = ipaddress.IPv6Network("2000::/3")
_NAT64 = ipaddress.IPv6Network("64:ff9b::/96")


def _is_public(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """May the worker connect to this address? `is_global` alone is not enough: it says True for
    ::/96, 64:ff9b::/96, ::ffff:0:0:0/96, fec0::/10 and 4000::/3. So IPv6 is allowed by a positive
    rule (global unicast 2000::/3 that Python also calls global), and the two forms that carry an
    IPv4 address are judged by that address: IPv4-mapped (::ffff:a.b.c.d) and NAT64
    (64:ff9b::/96, the form DNS64 networks use for public IPv4 hosts)."""
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None:
            return _is_public(address.ipv4_mapped)
        if address in _NAT64:
            return _is_public(ipaddress.IPv4Address(address.packed[-4:]))
        return address in _GLOBAL_UNICAST and address.is_global
    return address.is_global and not (
        address.is_multicast
        or address.is_loopback
        or address.is_link_local
        or address.is_unspecified
    )


def split_url(url: str) -> tuple[str, str, int, str]:
    """(scheme, host, port, path) of an http(s) URL, or URL_NOT_ALLOWED. No network."""
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise _refused("That is not a valid URL") from None
    if parts.scheme not in ("http", "https"):
        raise _refused("Only http and https URLs are accepted")
    host = (parts.hostname or "").lower().rstrip(".")
    if not host:
        raise _refused("The URL has no host")
    if parts.username is not None or parts.password is not None:
        raise _refused("A URL with a user name or password is not accepted")
    if host == "localhost" or host.endswith(".localhost"):
        raise _refused("That address is not public")
    found = _literal(host)
    if found is not None and not _is_public(found):
        raise _refused("That address is not public")
    path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    return parts.scheme, host, port or (443 if parts.scheme == "https" else 80), path


def check_url(url: str) -> None:
    """The cheap checks the route runs before queueing. Names are checked later, in the job."""
    split_url(url)


def _getaddrinfo(host: str, port: int) -> list[str]:
    return [str(info[4][0]) for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)]


def public_addresses(host: str, port: int, resolver: Resolver) -> list[str]:
    found = _literal(host)
    if found is not None:  # already an address: nothing to resolve
        return [str(found)]
    try:
        addresses = resolver(host, port)
    except OSError:
        addresses = []
    if not addresses:
        raise MediaError("URL_FETCH_FAILED", "The host name could not be resolved", True)
    for address in addresses:
        if not _is_public(ipaddress.ip_address(address.split("%")[0])):
            raise _refused("That name points to a non-public address")
    return addresses


class _HttpResponse:
    def __init__(self, connection: http.client.HTTPConnection, response: http.client.HTTPResponse):
        self._connection = connection
        self._response = response
        self.status = response.status

    def header(self, name: str) -> str | None:
        return self._response.getheader(name)

    def read(self, size: int) -> bytes:
        return self._response.read(size)

    def close(self) -> None:
        self._response.close()
        self._connection.close()


def pinned_open(
    scheme: str,
    ip: str,
    host: str,
    port: int,
    path: str,
    timeout_s: int,
    *,
    method: str = "GET",
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> Response:
    """Send `method` `path` to `ip`, presenting `host` for TLS and the Host header.

    A fetch only ever GETs; a callback POSTs a body with its own headers.
    """
    sock = socket.create_connection((ip, port), timeout=timeout_s)
    if scheme == "https":
        sock = ssl.create_default_context().wrap_socket(sock, server_hostname=host)
    connection = http.client.HTTPConnection(host, port, timeout=timeout_s)
    connection.sock = sock  # already connected (and wrapped): http.client will not connect again
    default = 443 if scheme == "https" else 80
    shown = f"[{host}]" if ":" in host else host
    connection.request(
        method,
        path,
        body=body,
        headers={
            "Host": shown if port == default else f"{shown}:{port}",
            "User-Agent": USER_AGENT,
            "Accept": "*/*",
            "Accept-Encoding": "identity",  # the byte count we cap must be the file's own
            **(headers or {}),
        },
    )
    return _HttpResponse(connection, connection.getresponse())


def download(
    url: str,
    max_bytes: int,
    *,
    timeout_s: int,
    max_redirects: int = 3,
    resolver: Resolver = _getaddrinfo,
    opener: Opener = pinned_open,
) -> bytes:
    for _ in range(max_redirects + 1):
        scheme, host, port, path = split_url(url)
        address = public_addresses(host, port, resolver)[0]
        try:
            response = opener(scheme, address, host, port, path, timeout_s)
        except (OSError, http.client.HTTPException):
            raise MediaError("URL_FETCH_FAILED", "The server could not be reached", True) from None
        try:
            if response.status in REDIRECTS:
                location = response.header("Location")
                if not location:
                    raise MediaError("URL_FETCH_FAILED", "A redirect had no Location", False)
                url = urljoin(url, location)
                continue
            return _read_body(response, max_bytes)
        finally:
            response.close()
    raise MediaError("URL_FETCH_FAILED", "Too many redirects", False)


def _read_body(response: Response, max_bytes: int) -> bytes:
    status = response.status
    if not 200 <= status < 300:
        retryable = status in RETRY_STATUS or status >= 500
        raise MediaError("URL_FETCH_FAILED", f"The server answered {status}", retryable)
    declared = response.header("Content-Length")
    if declared is not None and declared.isdigit() and int(declared) > max_bytes:
        raise MediaError("PAYLOAD_TOO_LARGE", "The file is larger than the allowed size", False)
    chunks: list[bytes] = []
    total = 0
    try:
        while chunk := response.read(CHUNK):
            total += len(chunk)
            if total > max_bytes:  # whatever the server said, stop at the limit
                raise MediaError(
                    "PAYLOAD_TOO_LARGE", "The file is larger than the allowed size", False
                )
            chunks.append(chunk)
    except (OSError, http.client.HTTPException):
        raise MediaError("URL_FETCH_FAILED", "The download was interrupted", True) from None
    if total == 0:
        raise MediaError("URL_FETCH_FAILED", "The file was empty", False)
    return b"".join(chunks)


# ---------------- the job ----------------
def submit_url(
    session: Session,
    url: str,
    queue: Queue,
    *,
    job_timeout_s: int | None = None,
    callback_url: str | None = None,
) -> str:
    """Check the URL's shape, record a job and queue the fetch. -> job_id. No network here."""
    check_url(url)
    job = Job(id=str(uuid.uuid4()), kind="intake")
    session.add(job)
    add_callback(session, job.id, callback_url)
    session.commit()  # the worker must be able to find the row
    timeout = job_timeout_s or MediaSettings().intake_job_timeout_s
    queued = queue.enqueue(fetch_job, job.id, url, **queue_kwargs(timeout))
    if callback_url:
        enqueue_callback(queue, job.id, after=queued)
    return job.id


def run_fetch(
    job_id: str,
    url: str,
    *,
    session_factory: "sessionmaker[Session]",
    store: ObjectStore,
    stt: SttProvider,
    work_dir: Path,
    fetch: Callable[[str], bytes],
    correlation_id: str | None = None,
) -> None:
    """Download, store the original, then carry on as an ordinary intake of the same job."""
    with bind(correlation_id=correlation_id, job_id=job_id):
        with session_factory() as session:
            job = session.get(Job, job_id)
            if job is None:
                raise ValueError(f"unknown fetch job {job_id!r}")
            try:
                data = fetch(url)
                put_source(store, data)
                video = claim_video(session, hashlib.sha256(data).hexdigest())
                job.video_id = video.id
                if video.status == "ready":  # dedupe: the work is already done
                    job.status, job.progress = "done", 100
                session.commit()
            except Exception as error:
                code, retryable = _classify(error)
                if isinstance(error, MediaError | StorageError | JobTimeoutException):
                    log.warning("fetch job %s failed: %s (retryable=%s)", job_id, code, retryable)
                else:  # the job row keeps only the code, so the cause must be kept here
                    log.exception("fetch job %s failed: %s", job_id, code)
                session.rollback()
                job.status, job.error_code, job.retryable = "failed", code, retryable
                session.commit()
                return
            finished = job.status == "done"
        if not finished:
            run_intake(
                job_id, session_factory=session_factory, store=store, stt=stt, work_dir=work_dir
            )


def fetch_job(job_id: str, url: str, correlation_id: str | None = None) -> None:
    """RQ entry point."""
    configure_logging()
    settings = FetchSettings()

    def fetch(target: str) -> bytes:
        return download(
            target,
            settings.url_max_bytes,
            timeout_s=settings.url_timeout_s,
            max_redirects=settings.url_max_redirects,
        )

    run_fetch(
        job_id,
        url,
        session_factory=get_session_factory(),
        store=get_store(),
        stt=get_stt(MediaSettings()),
        work_dir=Path(tempfile.gettempdir()),
        fetch=fetch,
        correlation_id=correlation_id,
    )
