"""Signed callbacks (I3): when a job ends, the caller's URL is told, and can prove who told it.

The body is the same JSON as `GET /jobs/{id}`. The signature is HMAC-SHA256 of the raw body bytes
under CALLBACK_HMAC_KEY, sent as `X-IncuBrix-Signature: sha256=<hex>`. Delivery is its own queued
job that waits for the main one, retries a few times, and never changes the main job's result.
The URL goes through the same guard as a URL fetch, again at delivery time, because a name can
point somewhere else a minute later.
"""

import hashlib
import hmac
import http.server
import inspect
import json
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any, ClassVar

import pytest
from pydantic import SecretStr
from rq import Queue
from sqlalchemy.orm import Session, sessionmaker

from app.api.errors import ERRORS
from app.api.schemas import JobView
from app.db import Job, JobCallback, Video, init_db, make_engine
from app.jobs import callbacks
from app.jobs.callbacks import (
    SIGNATURE_HEADER,
    CallbackSettings,
    callback_job,
    deliver,
    sign,
    verify,
)
from app.jobs.fetch import fetch_job, pinned_open
from app.jobs.render import output_key
from app.storage.memory import InMemoryObjectStore
from tests.fixtures.api import CALLBACK_KEY, seed_ready_video
from tests.unit.test_api_routes import (  # noqa: F401 - the api fixture, reused as is
    V1,
    VIDEO_BYTES,
    Api,
    api,
    error_of,
    start_session,
)
from tests.unit.test_logging import Lines, lines  # noqa: F401 - the fixture, reused as is
from tests.unit.test_url_fetch import PUBLIC, FakeResponse

URL = "https://hooks.example.com/incubrix?token=urlsecret123"
BODY = b'{"job_id":"j","status":"succeeded"}'


def settings(**fields: Any) -> CallbackSettings:
    base: dict[str, Any] = {
        "callback_hmac_key": SecretStr(CALLBACK_KEY),
        "callback_max_attempts": 4,
        "callback_backoff_s": 0.5,
    }
    return CallbackSettings(**{**base, **fields})


# --- the signature --------------------------------------------------------------------------


def test_the_signature_is_hmac_sha256_of_the_raw_body_in_the_documented_form() -> None:
    independent = hmac.new(CALLBACK_KEY.encode(), BODY, hashlib.sha256).hexdigest()

    assert sign(BODY, CALLBACK_KEY) == f"sha256={independent}"
    assert SIGNATURE_HEADER == "X-IncuBrix-Signature"


def test_a_genuine_signature_verifies() -> None:
    assert verify(BODY, sign(BODY, CALLBACK_KEY), CALLBACK_KEY) is True


def test_a_body_changed_by_one_byte_does_not_verify() -> None:
    header = sign(BODY, CALLBACK_KEY)

    assert verify(BODY.replace(b"succeeded", b"succeedeD"), header, CALLBACK_KEY) is False
    assert verify(BODY + b" ", header, CALLBACK_KEY) is False


def test_a_signature_made_with_another_key_does_not_verify() -> None:
    assert verify(BODY, sign(BODY, "some-other-key-000000"), CALLBACK_KEY) is False


@pytest.mark.parametrize(
    "header",
    [None, "", "sha256=", "sha256=zz", "sha1=" + "0" * 40, "0" * 64, "sha256=" + "0" * 63],
)
def test_a_missing_or_malformed_signature_does_not_verify(header: str | None) -> None:
    assert verify(BODY, header, CALLBACK_KEY) is False


def test_verify_decides_with_compare_digest_when_it_says_yes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[Any, Any]] = []

    def always_yes(a: Any, b: Any) -> bool:
        seen.append((a, b))
        return True

    monkeypatch.setattr(hmac, "compare_digest", always_yes)

    assert verify(BODY, "sha256=" + "0" * 64, CALLBACK_KEY) is True  # wrong, but it said yes
    assert seen


def test_verify_decides_with_compare_digest_when_it_says_no(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(hmac, "compare_digest", lambda a, b: False)

    assert verify(BODY, sign(BODY, CALLBACK_KEY), CALLBACK_KEY) is False


# --- delivery: the world it runs in ---------------------------------------------------------


@dataclass
class Sent:
    scheme: str
    ip: str
    host: str
    port: int
    path: str
    method: str
    body: bytes
    headers: dict[str, str]


@dataclass
class Sender:
    """A stand-in for the network: records each request, answers from `replies` (the last one
    repeats). A reply is a status code, or an exception to raise."""

    replies: list[int | Exception]
    sent: list[Sent] = field(default_factory=list)

    def __call__(
        self,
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
    ) -> FakeResponse:
        self.sent.append(Sent(scheme, ip, host, port, path, method, body or b"", headers or {}))
        reply = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(reply, Exception):
            raise reply
        return FakeResponse(reply)


@dataclass
class World:
    sessions: sessionmaker[Session]
    store: InMemoryObjectStore
    sleeps: list[float] = field(default_factory=list)


@pytest.fixture
def world() -> World:
    engine = make_engine("sqlite://")
    init_db(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)
    seed_ready_video(sessions)
    return World(sessions, InMemoryObjectStore())


def add_job(
    w: World,
    *,
    kind: str = "render",
    status: str = "done",
    error_code: str | None = None,
    retryable: bool = False,
    url: str | None = URL,
    job_id: str = "job-1",
) -> str:
    with w.sessions() as db:
        video = db.query(Video).one()
        db.add(
            Job(
                id=job_id,
                kind=kind,
                status=status,
                progress=100 if status == "done" else 0,
                error_code=error_code,
                retryable=retryable,
                video_id=video.id,
            )
        )
        if url is not None:
            db.add(JobCallback(job_id=job_id, url=url))
        db.commit()
    return job_id


def resolves_to(*addresses: str) -> Callable[[str, int], list[str]]:
    return lambda host, port: list(addresses)


def run(
    w: World,
    sender: Sender,
    *,
    config: CallbackSettings | None = None,
    resolver: Callable[[str, int], list[str]] | None = None,
    job_id: str = "job-1",
) -> str:
    return deliver(
        job_id,
        session_factory=w.sessions,
        store=w.store,
        settings=config or settings(),
        resolver=resolver or resolves_to(PUBLIC),
        opener=sender,
        sleep=w.sleeps.append,
    )


def row(w: World, job_id: str = "job-1") -> JobCallback:
    with w.sessions() as db:
        found = db.get(JobCallback, job_id)
        assert found is not None
        return found


# --- delivery: what is sent -----------------------------------------------------------------


def test_a_finished_job_is_posted_once_to_the_checked_address_with_a_signature_that_verifies(
    world: World,
) -> None:
    add_job(world)
    sender = Sender([200])

    state = run(world, sender)

    [sent] = sender.sent
    assert state == "delivered"
    assert (sent.method, sent.scheme, sent.ip, sent.host, sent.port) == (
        "POST",
        "https",
        PUBLIC,
        "hooks.example.com",
        443,
    )
    assert sent.path == "/incubrix?token=urlsecret123"
    assert sent.headers["Content-Type"] == "application/json"
    expected = hmac.new(CALLBACK_KEY.encode(), sent.body, hashlib.sha256).hexdigest()
    assert sent.headers[SIGNATURE_HEADER] == f"sha256={expected}"  # over the bytes as sent
    assert verify(sent.body, sent.headers[SIGNATURE_HEADER], CALLBACK_KEY)
    assert (row(world).state, row(world).attempts, row(world).last_status) == ("delivered", 1, 200)


def test_the_body_is_the_job_view_the_status_route_returns(world: World) -> None:
    add_job(world)
    world.store.put_bytes(output_key("job-1", "output.mp4"), b"video")
    sender = Sender([200])

    run(world, sender)

    body = json.loads(sender.sent[0].body)
    assert set(body) == set(JobView.model_fields)
    assert (body["job_id"], body["kind"], body["status"], body["progress"]) == (
        "job-1",
        "render",
        "succeeded",
        100,
    )
    assert body["links"] == {"output": f"memory://{output_key('job-1', 'output.mp4')}"}
    assert body["error"] is None


def test_a_failed_job_is_reported_with_the_same_error_shape_as_the_status_route(
    world: World,
) -> None:
    add_job(world, status="failed", error_code="RENDER_TIMEOUT", retryable=True)
    sender = Sender([200])

    run(world, sender)

    body = json.loads(sender.sent[0].body)
    assert body["status"] == "failed" and body["links"] == {}
    assert set(body["error"]) == {"code", "message", "retryable", "details"}
    assert body["error"]["code"] == "RENDER_TIMEOUT" and body["error"]["retryable"] is True


# --- delivery: when it is sent, and when not ------------------------------------------------


@pytest.mark.parametrize("status", ["queued", "running"])
def test_a_job_that_has_not_ended_is_not_reported(world: World, status: str) -> None:
    add_job(world, status=status)
    sender = Sender([200])

    state = run(world, sender)

    assert sender.sent == [] and state == "pending" == row(world).state


def test_a_job_with_no_callback_sends_nothing(world: World) -> None:
    add_job(world, url=None)
    sender = Sender([200])

    state = run(world, sender)

    assert sender.sent == [] and state == "none"


def test_a_job_already_reported_is_not_reported_twice(world: World) -> None:
    add_job(world)
    sender = Sender([200])

    run(world, sender)
    again = run(world, sender)

    assert len(sender.sent) == 1 and again == "delivered"


@pytest.mark.parametrize("status", [500, 502, 503, 429, 408])
def test_a_server_that_is_busy_or_down_is_tried_again_after_a_growing_wait(
    world: World, status: int
) -> None:
    add_job(world)
    sender = Sender([status, status, 200])

    state = run(world, sender)

    assert state == "delivered" and len(sender.sent) == 3
    assert world.sleeps == [0.5, 1.0]  # backoff doubles
    assert (row(world).attempts, row(world).last_status) == (3, 200)


def test_a_dropped_connection_is_tried_again(world: World) -> None:
    add_job(world)
    sender = Sender([ConnectionResetError("reset"), TimeoutError("slow"), 204])

    assert run(world, sender) == "delivered" and len(sender.sent) == 3


@pytest.mark.parametrize("status", [400, 401, 403, 404, 410, 422])
def test_a_refusal_by_the_receiver_is_not_retried(world: World, status: int) -> None:
    add_job(world)
    sender = Sender([status])

    state = run(world, sender)

    assert state == "failed" and len(sender.sent) == 1 and world.sleeps == []
    assert row(world).last_status == status


def test_a_redirect_is_not_followed(world: World) -> None:
    add_job(world)
    sender = Sender([302])

    state = run(world, sender)

    assert state == "failed" and len(sender.sent) == 1  # the new address was never checked


def test_giving_up_leaves_the_job_exactly_as_it_was(world: World, lines: Lines) -> None:
    add_job(world)
    sender = Sender([503])

    state = run(world, sender)

    assert state == "failed" and len(sender.sent) == 4 and len(world.sleeps) == 3
    assert (row(world).state, row(world).attempts) == ("failed", 4)
    with world.sessions() as db:
        job = db.get(Job, "job-1")
        assert job is not None and (job.status, job.error_code) == ("done", None)
    assert any(line["level"] == "WARNING" and "job-1" in line["message"] for line in lines.all())


def test_the_number_of_attempts_comes_from_the_settings(world: World) -> None:
    add_job(world)
    sender = Sender([500])

    run(world, sender, config=settings(callback_max_attempts=2))

    assert len(sender.sent) == 2


# --- delivery: where it is allowed to go ----------------------------------------------------


def test_a_name_that_now_points_inside_our_network_is_not_called(world: World) -> None:
    add_job(world)
    sender = Sender([200])

    state = run(world, sender, resolver=resolves_to("10.0.0.5"))

    assert state == "failed" and sender.sent == [] and world.sleeps == []  # refusal is not retried


@pytest.mark.parametrize(
    "url", ["http://127.0.0.1/hook", "http://169.254.169.254/latest", "ftp://example.com/x"]
)
def test_an_address_that_is_not_public_is_never_called_even_if_it_got_into_the_table(
    world: World, url: str
) -> None:
    add_job(world, url=url)
    sender = Sender([200])

    assert run(world, sender) == "failed" and sender.sent == []


def test_a_name_that_does_not_resolve_is_tried_again_like_any_network_trouble(
    world: World,
) -> None:
    add_job(world)
    sender = Sender([200])

    state = run(world, sender, resolver=resolves_to())

    assert state == "failed" and sender.sent == [] and len(world.sleeps) == 3


def test_without_a_key_nothing_is_sent_unsigned(world: World, lines: Lines) -> None:
    add_job(world)
    sender = Sender([200])

    state = run(world, sender, config=settings(callback_hmac_key=SecretStr("")))

    assert state == "failed" and sender.sent == []
    assert any("CALLBACK_HMAC_KEY" in line["message"] for line in lines.all())


# --- delivery: what is logged ---------------------------------------------------------------


def test_the_log_names_the_job_and_the_host_but_never_the_key_or_the_url_query(
    world: World, lines: Lines, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(
        "CALLBACK_HMAC_KEY", raising=False
    )  # not redaction: our code must not log it
    add_job(world)

    run(world, Sender([503]))

    text = lines.text()
    assert CALLBACK_KEY not in text and "urlsecret123" not in text
    ours = [line for line in lines.all() if line["logger"].startswith("app.jobs.callbacks")]
    assert ours and all(line["job_id"] == "job-1" for line in ours)
    assert any("hooks.example.com" in line["message"] for line in ours)


# --- the queued job -------------------------------------------------------------------------


def test_the_queued_job_delivers_with_the_real_wiring_and_hides_nothing_it_needs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    called: list[str] = []
    monkeypatch.setattr(callbacks, "get_session_factory", lambda: "sessions")
    monkeypatch.setattr(callbacks, "get_store", lambda: "store")
    monkeypatch.setattr(
        callbacks, "deliver", lambda job_id, **kwargs: called.append(job_id) or "delivered"
    )

    callback_job("job-9", correlation_id="c-9")

    assert called == ["job-9"]


def test_the_queued_job_never_fails_because_delivery_did(
    monkeypatch: pytest.MonkeyPatch, lines: Lines
) -> None:
    def explode(job_id: str, **kwargs: Any) -> str:
        raise RuntimeError("the database went away")

    monkeypatch.setattr(callbacks, "get_session_factory", lambda: "sessions")
    monkeypatch.setattr(callbacks, "get_store", lambda: "store")
    monkeypatch.setattr(callbacks, "deliver", explode)

    callback_job("job-9")  # must not raise: RQ would mark a job failed that already succeeded

    assert any("job-9" in line["message"] and line["level"] == "ERROR" for line in lines.all())


# --- the real transport ---------------------------------------------------------------------


class _Receiver(http.server.BaseHTTPRequestHandler):
    seen: ClassVar[dict[str, Any]] = {}

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers["Content-Length"]))
        wanted = hmac.new(CALLBACK_KEY.encode(), body, hashlib.sha256).hexdigest()
        type(self).seen = {
            "host": self.headers["Host"],
            "type": self.headers["Content-Type"],
            "genuine": self.headers[SIGNATURE_HEADER] == f"sha256={wanted}",
            "body": body,
            "path": self.path,
        }
        self.send_response(204)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, format: str, *args: Any) -> None:
        pass


@pytest.fixture
def receiver() -> Iterator[int]:
    server = http.server.HTTPServer(("127.0.0.1", 0), _Receiver)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server.server_address[1]
    server.shutdown()
    thread.join()


def test_a_real_receiver_can_check_the_signature_of_what_arrives(
    world: World, receiver: int
) -> None:
    add_job(world, url=f"http://hooks.example.com:{receiver}/in?x=1")

    def to_localhost(
        scheme: str, ip: str, host: str, port: int, path: str, timeout_s: int, **kw: Any
    ) -> Any:
        return pinned_open(
            scheme, "127.0.0.1", host, port, path, timeout_s, **kw
        )  # the test server

    state = deliver(
        "job-1",
        session_factory=world.sessions,
        store=world.store,
        settings=settings(),
        resolver=resolves_to(PUBLIC),
        opener=to_localhost,
        sleep=world.sleeps.append,
    )

    seen = _Receiver.seen
    assert state == "delivered" and seen["genuine"] is True
    assert seen["host"] == f"hooks.example.com:{receiver}" and seen["path"] == "/in?x=1"
    assert seen["type"] == "application/json" and json.loads(seen["body"])["job_id"] == "job-1"


# --- registering a callback on a request ----------------------------------------------------


def registered(api: Api, job_id: str) -> JobCallback | None:
    with api.sessions() as db:
        return db.get(JobCallback, job_id)


def test_a_url_intake_can_ask_for_a_callback_and_the_delivery_waits_for_the_job(
    api: Api,
) -> None:
    response = api.client.post(
        f"{V1}/videos", json={"url": "https://example.com/a.mp4", "callback_url": URL}
    )

    job_id = response.json()["job_id"]
    stored = registered(api, job_id)
    assert response.status_code == 202 and stored is not None
    assert (stored.url, stored.state, stored.attempts) == (URL, "pending", 0)
    [(_, args, kwargs)] = api.queue.named("callback_job")
    assert args == (job_id,)
    waits_for = kwargs["depends_on"]  # RQ's Dependency: the fetch job, and "even if it failed"
    assert waits_for.dependencies == [api.queue.returned[0]] and waits_for.allow_failure is True
    assert kwargs["job_timeout"] > 0
    assert api.queue.calls[0][0] is fetch_job


def test_an_upload_can_ask_for_a_callback_in_a_form_field(api: Api) -> None:
    response = api.client.post(
        f"{V1}/videos",
        files={"file": ("a.mp4", VIDEO_BYTES, "video/mp4")},
        data={"callback_url": URL},
    )

    stored = registered(api, response.json()["job_id"])
    assert response.status_code == 202 and stored is not None and stored.url == URL
    assert len(api.queue.named("callback_job")) == 1


def test_an_upload_that_is_already_done_still_gets_its_callback(api: Api) -> None:
    seed_ready_video(api.sessions, sha=hashlib.sha256(VIDEO_BYTES).hexdigest())

    response = api.client.post(
        f"{V1}/videos",
        files={"file": ("a.mp4", VIDEO_BYTES, "video/mp4")},
        data={"callback_url": URL},
    )

    assert response.json()["status"] == "succeeded"
    assert api.queue.named("intake_job") == []  # nothing to wait for ...
    [(_, args, kwargs)] = api.queue.named("callback_job")  # ... so the callback goes straight out
    assert args == (response.json()["job_id"],) and "depends_on" not in kwargs


def test_a_render_can_ask_for_a_callback(api: Api) -> None:
    session_id = start_session(api)

    response = api.client.post(
        f"{V1}/sessions/{session_id}/render", json={"callback_url": URL, "preset": "social"}
    )

    stored = registered(api, response.json()["job_id"])
    assert response.status_code == 202 and stored is not None and stored.url == URL
    [(_, args, kwargs)] = api.queue.named("callback_job")
    assert args == (response.json()["job_id"],)
    assert kwargs["depends_on"].dependencies == [api.queue.returned[0]]


def test_every_keyword_we_give_the_queue_is_one_rq_takes_or_the_job_accepts(api: Api) -> None:
    """RQ hands any keyword it does not know to the job function. The fake queue cannot tell, so
    ask RQ itself which ones it keeps for itself and check the rest against the job's signature."""
    api.client.post(f"{V1}/videos", json={"url": "https://example.com/a.mp4", "callback_url": URL})
    [(func, args, kwargs)] = api.queue.named("callback_job")

    parsed = Queue.parse_args(func, *args, **kwargs)

    inspect.signature(callback_job).bind(*parsed.args, **parsed.kwargs)  # TypeError if one leaks
    assert parsed.depends_on is not None and parsed.timeout == kwargs["job_timeout"]


def test_a_request_with_no_callback_queues_none(api: Api) -> None:
    api.client.post(f"{V1}/videos", json={"url": "https://example.com/a.mp4"})
    api.client.post(f"{V1}/sessions/{start_session(api)}/render")

    assert api.queue.named("callback_job") == []
    with api.sessions() as db:
        assert db.query(JobCallback).count() == 0


@pytest.mark.parametrize(
    "url", ["ftp://example.com/x", "http://127.0.0.1/x", "http://localhost/x", "not a url"]
)
def test_a_callback_url_that_is_not_allowed_is_refused_before_anything_is_created(
    api: Api, url: str
) -> None:
    response = api.client.post(
        f"{V1}/videos", json={"url": "https://example.com/a.mp4", "callback_url": url}
    )

    assert response.status_code == 422 and error_of(response)["code"] == "URL_NOT_ALLOWED"
    assert api.queue.calls == []
    with api.sessions() as db:
        assert db.query(Job).count() == 0


def test_a_callback_url_that_is_very_long_is_refused(api: Api) -> None:
    long_url = "https://example.com/" + "a" * 2100

    response = api.client.post(
        f"{V1}/videos", json={"url": "https://example.com/a.mp4", "callback_url": long_url}
    )

    assert response.status_code == 422 and error_of(response)["code"] == "VALIDATION_FAILED"


def test_asking_for_a_callback_when_the_server_has_no_key_is_refused(api: Api) -> None:
    from app.api import deps
    from app.api.main import app

    app.dependency_overrides[deps.get_callback_settings] = lambda: CallbackSettings(
        callback_hmac_key=SecretStr("")  # said outright: .env.example sets a key, so the env cannot
    )

    response = api.client.post(
        f"{V1}/videos", json={"url": "https://example.com/a.mp4", "callback_url": URL}
    )

    assert response.status_code == 422 and error_of(response)["code"] == "VALIDATION_FAILED"
    assert "callback" in error_of(response)["message"].lower() and api.queue.calls == []


def test_the_callback_url_is_not_echoed_in_any_answer(api: Api) -> None:
    response = api.client.post(
        f"{V1}/videos", json={"url": "https://example.com/a.mp4", "callback_url": URL}
    )
    job = api.client.get(f"{V1}/jobs/{response.json()['job_id']}")

    assert "urlsecret123" not in response.text + job.text


def test_the_new_error_codes_are_registered() -> None:
    assert "URL_NOT_ALLOWED" in ERRORS and "UNAUTHORIZED" in ERRORS and "RATE_LIMITED" in ERRORS
