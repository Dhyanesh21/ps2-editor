"""Files in by URL (I7): fetched inside the job, never by the route, and never from inside our network.

The guard is the point of these tests. A URL typed by a user must not make the worker call
`http://169.254.169.254/` (cloud credentials), Redis, Postgres or SeaweedFS on the Docker network.
So: http/https only, every resolved address must be public, the connection goes to the address
we checked (not to a name that could resolve differently a moment later), redirects are re-checked,
and the download stops at a configured size.
"""

import hashlib
import http.server
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.db import Job, Video, init_db, make_engine
from app.jobs.fetch import (
    Response,
    check_url,
    download,
    pinned_open,
    run_fetch,
    submit_url,
)
from app.media.errors import MediaError
from app.media.stt import MockSTT
from app.storage.memory import InMemoryObjectStore
from app.storage.sources import source_key
from tests.fixtures.api import DEEPGRAM_SAMPLE, FakeQueue, seed_ready_video

PUBLIC = "93.184.216.34"
CAP = 1000


class FakeResponse:
    def __init__(
        self, status: int = 200, body: bytes = b"", headers: dict[str, str] | None = None
    ) -> None:
        self.status = status
        self._headers = {k.lower(): v for k, v in (headers or {}).items()}
        self._body = body
        self.read_total = 0

    def header(self, name: str) -> str | None:
        return self._headers.get(name.lower())

    def read(self, size: int) -> bytes:
        chunk, self._body = self._body[:size], self._body[size:]
        self.read_total += len(chunk)
        return chunk

    def close(self) -> None:
        pass


class Net:
    """A resolver and an opener in one, so a test can say what the network looks like."""

    def __init__(
        self, hosts: dict[str, list[str]], pages: dict[str, FakeResponse] | None = None
    ) -> None:
        self.hosts = hosts
        self.pages = pages or {}
        self.opened: list[tuple[str, str, str, int, str]] = []

    def resolve(self, host: str, port: int) -> list[str]:
        if host not in self.hosts:
            raise OSError("name not known")
        return self.hosts[host]

    def open(
        self, scheme: str, ip: str, host: str, port: int, path: str, timeout_s: int
    ) -> Response:
        self.opened.append((scheme, ip, host, port, path))
        return self.pages[f"{host}{path}"]


def fetch(net: Net, url: str, cap: int = CAP) -> bytes:
    return download(url, cap, timeout_s=5, resolver=net.resolve, opener=net.open)


def code_of(call: Callable[[], Any]) -> tuple[str, bool]:
    with pytest.raises(MediaError) as raised:
        call()
    return raised.value.code, raised.value.retryable


# --- what a URL may look like (checked by the route, no network) ----------------------------


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "ftp://example.com/a.mp4",
        "gopher://example.com/",
        "javascript:alert(1)",
        "http:///no-host",
        "https://user:secret@example.com/a.mp4",
        "http://127.0.0.1/a.mp4",
        "http://localhost./a.mp4",
        "http://[::1]/a.mp4",
        "http://10.0.0.5/a.mp4",
        "http://172.16.3.4/a.mp4",
        "http://192.168.1.1/a.mp4",
        "http://169.254.169.254/latest/meta-data/",
        "http://0.0.0.0/a.mp4",
        "http://[::ffff:127.0.0.1]/a.mp4",
        "http://[fd00::1]/a.mp4",
        "http://2130706433/a.mp4",  # 127.0.0.1 written as one number
        "http://[::10.0.0.1]/a.mp4",  # IPv4-compatible IPv6
        "http://[::127.0.0.1]/a.mp4",
        "http://[64:ff9b::7f00:1]/a.mp4",  # NAT64 for 127.0.0.1
        "http://[64:ff9b::a00:1]/a.mp4",  # NAT64 for 10.0.0.1
        "http://[::ffff:0:a00:1]/a.mp4",  # SIIT (IPv4-translated) for 10.0.0.1
    ],
)
def test_urls_that_point_inward_or_use_another_scheme_are_refused_up_front(url: str) -> None:
    assert code_of(lambda: check_url(url)) == ("URL_NOT_ALLOWED", False)


@pytest.mark.parametrize("url", ["http://example.com/a.mp4", "https://example.com:8443/a.mp4?x=1"])
def test_ordinary_urls_pass_the_up_front_check(url: str) -> None:
    check_url(url)  # does not raise; DNS is the job's business


# --- the address policy, range by range -----------------------------------------------------
# `ipaddress.is_global` is wrong for several special-purpose IPv6 ranges (it says True for ::/96,
# 64:ff9b::/96, ::ffff:0:0:0/96, fec0::/10 and 4000::/3), so IPv6 is allowed by a positive rule.

POLICY = [
    # (address, public?)
    ("8.8.8.8", True),
    ("2606:4700::1111", True),
    ("::ffff:8.8.8.8", True),  # IPv4-mapped: judged by the IPv4 inside
    ("64:ff9b::808:808", True),  # NAT64 of a public IPv4 (DNS64 networks)
    ("127.0.0.1", False),
    ("10.0.0.1", False),
    ("100.64.0.1", False),  # shared address space
    ("169.254.169.254", False),  # cloud metadata
    ("192.0.0.8", False),
    ("198.18.0.1", False),
    ("224.0.0.1", False),
    ("255.255.255.255", False),
    ("0.0.0.0", False),
    ("::1", False),
    ("::", False),
    ("::ffff:10.0.0.1", False),
    ("::ffff:127.0.0.1", False),
    ("::10.0.0.1", False),  # IPv4-compatible (deprecated)
    ("::127.0.0.1", False),
    ("::8.8.8.8", False),  # refused wholesale: nothing legitimate lives in ::/96
    ("64:ff9b::7f00:1", False),  # NAT64 of 127.0.0.1
    ("64:ff9b::a00:1", False),  # NAT64 of 10.0.0.1
    ("64:ff9b::a9fe:a9fe", False),  # NAT64 of the metadata address
    ("64:ff9b:1::a00:1", False),  # local-use NAT64
    ("::ffff:0:a00:1", False),  # SIIT of 10.0.0.1
    ("::ffff:0:808:808", False),  # SIIT: refused wholesale
    ("2002:a00:1::", False),  # 6to4
    ("2002:808:808::", False),
    ("2001:0:4136:e378:8000:63bf:3fff:fdd2", False),  # Teredo
    ("fc00::1", False),  # unique local
    ("fe80::1", False),  # link local
    ("fec0::1", False),  # site local
    ("ff02::1", False),  # multicast
    ("2001:db8::1", False),  # documentation
    ("100::1", False),  # discard-only
    ("2001:2::1", False),  # benchmarking
    ("4000::1", False),  # outside global unicast
]


@pytest.mark.parametrize(("address", "public"), POLICY)
def test_a_name_resolving_to_a_special_purpose_range_is_judged_by_policy(
    address: str, public: bool
) -> None:
    from app.jobs.fetch import public_addresses

    def resolve() -> list[str]:
        return public_addresses("name.example", 80, lambda host, port: [address])

    if public:
        assert resolve() == [address]
    else:
        assert code_of(resolve) == ("URL_NOT_ALLOWED", False)


def test_an_allowed_nat64_address_is_still_connected_to_directly_with_the_name_kept() -> None:
    net = Net(
        {"dns64.example": ["64:ff9b::808:808"]},
        {"dns64.example/a.mp4": FakeResponse(200, b"video")},
    )

    assert fetch(net, "https://dns64.example/a.mp4") == b"video"

    assert net.opened == [("https", "64:ff9b::808:808", "dns64.example", 443, "/a.mp4")]


# --- the download ---------------------------------------------------------------------------


def test_a_good_download_returns_the_bytes_and_connects_to_the_checked_address() -> None:
    net = Net({"example.com": [PUBLIC]}, {"example.com/a.mp4": FakeResponse(200, b"video")})

    assert fetch(net, "https://example.com/a.mp4") == b"video"

    # the connection goes to the address that was checked, with the name kept for TLS and Host
    assert net.opened == [("https", PUBLIC, "example.com", 443, "/a.mp4")]


@pytest.mark.parametrize(
    "address",
    [
        "10.1.2.3",
        "127.0.0.1",
        "169.254.169.254",
        "::1",
        "fd00::5",
        "::10.0.0.1",
        "::127.0.0.1",
        "64:ff9b::7f00:1",
        "64:ff9b::a00:1",
    ],
)
def test_a_name_that_resolves_inward_is_refused_before_any_connection(address: str) -> None:
    net = Net({"sneaky.example": [address]})

    assert code_of(lambda: fetch(net, "http://sneaky.example/a.mp4")) == ("URL_NOT_ALLOWED", False)
    assert net.opened == []


def test_one_private_address_among_public_ones_refuses_the_whole_name() -> None:
    net = Net({"mixed.example": [PUBLIC, "10.0.0.9"]})

    assert code_of(lambda: fetch(net, "http://mixed.example/a.mp4")) == ("URL_NOT_ALLOWED", False)
    assert net.opened == []


def test_a_name_that_does_not_resolve_is_a_retryable_fetch_failure() -> None:
    assert code_of(lambda: fetch(Net({}), "http://nowhere.example/a.mp4")) == (
        "URL_FETCH_FAILED",
        True,
    )


def test_a_redirect_to_an_inward_name_is_refused() -> None:
    net = Net(
        {"example.com": [PUBLIC], "internal.corp": ["10.0.0.1"]},
        {"example.com/a.mp4": FakeResponse(302, headers={"Location": "http://internal.corp/x"})},
    )

    assert code_of(lambda: fetch(net, "http://example.com/a.mp4")) == ("URL_NOT_ALLOWED", False)
    assert [o[2] for o in net.opened] == ["example.com"]  # never connected to internal.corp


def test_a_redirect_to_another_scheme_is_refused() -> None:
    net = Net(
        {"example.com": [PUBLIC]},
        {"example.com/a.mp4": FakeResponse(301, headers={"Location": "file:///etc/passwd"})},
    )

    assert code_of(lambda: fetch(net, "http://example.com/a.mp4")) == ("URL_NOT_ALLOWED", False)


def test_a_relative_redirect_is_followed() -> None:
    net = Net(
        {"example.com": [PUBLIC]},
        {
            "example.com/a.mp4": FakeResponse(307, headers={"Location": "/b.mp4"}),
            "example.com/b.mp4": FakeResponse(200, b"moved"),
        },
    )

    assert fetch(net, "http://example.com/a.mp4") == b"moved"


def test_a_redirect_loop_gives_up() -> None:
    net = Net(
        {"example.com": [PUBLIC]},
        {"example.com/a": FakeResponse(302, headers={"Location": "/a"})},
    )
    # FakeResponse is reused, which is fine: it has no body to read

    assert code_of(lambda: fetch(net, "http://example.com/a")) == ("URL_FETCH_FAILED", False)


def test_a_declared_size_over_the_limit_is_refused_without_reading_the_body() -> None:
    page = FakeResponse(200, b"x" * 10, {"Content-Length": str(CAP + 1)})
    net = Net({"example.com": [PUBLIC]}, {"example.com/a": page})

    assert code_of(lambda: fetch(net, "http://example.com/a")) == ("PAYLOAD_TOO_LARGE", False)
    assert page.read_total == 0


def test_a_body_that_outgrows_the_limit_is_cut_off_without_a_declared_size() -> None:
    page = FakeResponse(200, b"x" * (CAP * 50))  # no Content-Length: the stream decides
    net = Net({"example.com": [PUBLIC]}, {"example.com/a": page})

    assert code_of(lambda: fetch(net, "http://example.com/a")) == ("PAYLOAD_TOO_LARGE", False)
    assert page.read_total <= CAP + 64 * 1024  # stopped after at most one chunk past the limit


def test_a_body_of_exactly_the_limit_is_accepted() -> None:
    net = Net({"example.com": [PUBLIC]}, {"example.com/a": FakeResponse(200, b"x" * CAP)})

    assert len(fetch(net, "http://example.com/a")) == CAP


@pytest.mark.parametrize(
    ("status", "retryable"),
    [(404, False), (403, False), (410, False), (408, True), (429, True), (503, True)],
)
def test_http_errors_say_whether_trying_again_could_help(status: int, retryable: bool) -> None:
    net = Net({"example.com": [PUBLIC]}, {"example.com/a": FakeResponse(status)})

    assert code_of(lambda: fetch(net, "http://example.com/a")) == ("URL_FETCH_FAILED", retryable)


def test_an_empty_body_is_a_fetch_failure() -> None:
    net = Net({"example.com": [PUBLIC]}, {"example.com/a": FakeResponse(200, b"")})

    assert code_of(lambda: fetch(net, "http://example.com/a")) == ("URL_FETCH_FAILED", False)


# --- the real transport, against a throwaway local server -----------------------------------


class _Handler(http.server.BaseHTTPRequestHandler):
    seen_host: str | None = None

    def do_GET(self) -> None:
        type(self).seen_host = self.headers.get("Host")
        body = b"hello"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:  # silence the test output
        pass


@pytest.fixture
def local_server() -> Iterator[int]:
    server = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server.server_address[1]
    server.shutdown()
    thread.join()


def test_the_real_transport_connects_to_the_given_address_and_sends_the_original_host(
    local_server: int,
) -> None:
    response = pinned_open("http", "127.0.0.1", "videos.example", local_server, "/f", 5)

    assert response.status == 200
    assert response.read(100) == b"hello"
    assert _Handler.seen_host == f"videos.example:{local_server}"
    response.close()


# --- the job --------------------------------------------------------------------------------


@pytest.fixture
def engine() -> Engine:
    engine = make_engine("sqlite://")
    init_db(engine)
    return engine


@pytest.fixture
def sessions(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(engine, expire_on_commit=False)


@pytest.fixture
def store() -> InMemoryObjectStore:
    return InMemoryObjectStore()


def test_submitting_a_url_queues_a_fetch_job_and_touches_no_network(
    sessions: sessionmaker[Session],
) -> None:
    queue = FakeQueue()

    with sessions() as db:
        job_id = submit_url(db, "https://example.com/a.mp4", queue)

        job = db.get(Job, job_id)
        assert job is not None
        assert (job.kind, job.status, job.progress, job.video_id) == ("intake", "queued", 0, None)
    [(func, args, kwargs)] = queue.calls
    assert func.__name__ == "fetch_job" and args == (job_id, "https://example.com/a.mp4")
    assert kwargs["job_timeout"] > 0


def test_submitting_a_bad_url_queues_nothing(sessions: sessionmaker[Session]) -> None:
    queue = FakeQueue()

    with sessions() as db:
        assert code_of(lambda: submit_url(db, "http://127.0.0.1/a", queue)) == (
            "URL_NOT_ALLOWED",
            False,
        )
        assert db.scalars(select(Job)).all() == []
    assert queue.calls == []


def run(
    job_id: str,
    url: str,
    sessions: sessionmaker[Session],
    store: InMemoryObjectStore,
    tmp_path: Path,
    fetch_bytes: Callable[[str], bytes],
) -> None:
    run_fetch(
        job_id,
        url,
        session_factory=sessions,
        store=store,
        stt=MockSTT(DEEPGRAM_SAMPLE),
        work_dir=tmp_path,
        fetch=fetch_bytes,
    )


def test_a_fetched_file_is_stored_unchanged_and_goes_through_intake(
    sessions: sessionmaker[Session], store: InMemoryObjectStore, av_clip: Path, tmp_path: Path
) -> None:
    data = av_clip.read_bytes()
    with sessions() as db:
        job_id = submit_url(db, "https://example.com/a.mp4", FakeQueue())

    run(job_id, "https://example.com/a.mp4", sessions, store, tmp_path, lambda url: data)

    sha = hashlib.sha256(data).hexdigest()
    assert store.get_bytes(source_key(sha)) == data  # M1: the original, byte for byte
    with sessions() as db:
        job = db.get(Job, job_id)
        assert job is not None and (job.status, job.progress) == ("done", 100)
        video = db.get(Video, job.video_id or "")
        assert video is not None and video.status == "ready" and video.sha256 == sha


def test_a_url_for_a_video_already_ready_does_not_run_intake_again(
    sessions: sessionmaker[Session], store: InMemoryObjectStore, tmp_path: Path
) -> None:
    sha = hashlib.sha256(b"x").hexdigest()
    video_id = seed_ready_video(sessions, sha=sha)
    with sessions() as db:
        job_id = submit_url(db, "https://example.com/a.mp4", FakeQueue())

    # b"x" is not a video: if intake ran again it would fail, so "done" proves it was skipped
    run(job_id, "https://example.com/a.mp4", sessions, store, tmp_path, lambda url: b"x")

    with sessions() as db:
        job = db.get(Job, job_id)
        assert job is not None and (job.status, job.progress) == ("done", 100)
        assert job.video_id == video_id


@pytest.mark.parametrize(
    ("error", "code", "retryable"),
    [
        (MediaError("URL_NOT_ALLOWED", "inward", False), "URL_NOT_ALLOWED", False),
        (MediaError("URL_FETCH_FAILED", "503", True), "URL_FETCH_FAILED", True),
        (MediaError("PAYLOAD_TOO_LARGE", "big", False), "PAYLOAD_TOO_LARGE", False),
        (RuntimeError("secret detail"), "INTAKE_INTERNAL_ERROR", False),
    ],
)
def test_a_failed_fetch_fails_the_job_and_stores_nothing(
    sessions: sessionmaker[Session],
    store: InMemoryObjectStore,
    tmp_path: Path,
    error: Exception,
    code: str,
    retryable: bool,
) -> None:
    with sessions() as db:
        job_id = submit_url(db, "https://example.com/a.mp4", FakeQueue())

    def boom(url: str) -> bytes:
        raise error

    run(job_id, "https://example.com/a.mp4", sessions, store, tmp_path, boom)

    with sessions() as db:
        job = db.get(Job, job_id)
        assert job is not None
        assert (job.status, job.error_code, job.retryable) == ("failed", code, retryable)
        assert db.scalars(select(Video)).all() == []
    assert store.put_count == 0  # nothing was written
