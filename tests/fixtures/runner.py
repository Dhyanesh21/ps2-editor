"""Transports for the runner tests: a scripted one, and one that talks to the real app in-process.

The runner only sees `runner.http.Transport`, so the same runner code is checked against a script
of replies (exact control of 200/202/poll counts) and against the real FastAPI app (real answers).
"""

import json
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy.orm import Session, sessionmaker

from app.api import deps
from app.api.main import app
from app.api.settings import ApiSettings
from app.api.storage_deps import require_store
from app.db import init_db, make_engine
from app.jobs.instructions import InstructionSettings, run_instruction_job
from app.storage.memory import InMemoryObjectStore
from runner.http import Reply
from tests.fixtures.api import TOKEN, FakeRedis, InlineQueue, mock_deps

V1 = "/api/v1"


@dataclass
class Sent:
    method: str
    path: str
    headers: dict[str, str]
    body: bytes | None


@dataclass
class ScriptedTransport:
    """Hands back `replies` in order and records every request; `files` answers `fetch`."""

    replies: list[Reply]
    files: dict[str, bytes] = field(default_factory=dict)
    sent: list[Sent] = field(default_factory=list)

    def request(
        self, method: str, path: str, headers: dict[str, str], body: bytes | None = None
    ) -> Reply:
        self.sent.append(Sent(method, path, dict(headers), body))
        assert self.replies, f"no reply scripted for {method} {path}"
        return self.replies.pop(0)

    def fetch(self, url: str) -> bytes:
        return self.files[url]


def reply(status: int, body: Any = None, location: str | None = None) -> Reply:
    headers = {"location": location} if location else {}
    return Reply(status=status, headers=headers, body=body)


def job(job_id: str, status: str, **extra: Any) -> dict[str, Any]:
    view: dict[str, Any] = {
        "job_id": job_id,
        "kind": extra.pop("kind", "instruction"),
        "status": status,
        "progress": 100 if status in ("succeeded", "failed") else 0,
        "video_id": None,
        "links": {},
        "error": None,
        "result": None,
    }
    view.update(extra)
    return view


def answer(status: str = "applied", timeline_hash: str = "h" * 64, **extra: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "status": status,
        "action": "edit",
        "summary": "Done.",
        "timeline_hash": timeline_hash,
        "ops": [],
        "time_policy": "current_output",
        "warnings": [],
        "code": None,
        "question": None,
        "parts": [],
        "render_job_id": None,
    }
    body.update(extra)
    return body


class TestClientTransport:
    """`runner.http.Transport` over FastAPI's TestClient; `memory://` links read the fake store."""

    __test__ = False  # not a test class, despite the name

    def __init__(self, client: TestClient, store: InMemoryObjectStore) -> None:
        self.client = client
        self.store = store
        self.sent: list[Sent] = []

    def request(
        self, method: str, path: str, headers: dict[str, str], body: bytes | None = None
    ) -> Reply:
        self.sent.append(Sent(method, path, dict(headers), body))
        response = self.client.request(method, path, headers=headers, content=body)
        try:
            parsed: Any = response.json()
        except ValueError:
            parsed = None
        return Reply(
            status=response.status_code,
            headers={k.lower(): v for k, v in response.headers.items()},
            body=parsed,
        )

    def fetch(self, url: str) -> bytes:
        return self.store.get_bytes(url.removeprefix("memory://"))


class TimedQueue(InlineQueue):
    """InlineQueue whose instruction jobs run on a worker thread after `delay_for(text)` seconds.

    Intake and render still run at once. A delay shorter than the route's wait gives a 200, a
    longer one a 202, and one close to it can land either way: that is the race the runner must
    not care about.
    """

    def __init__(
        self,
        sessions: sessionmaker[Session],
        store: InMemoryObjectStore,
        delay_for: Callable[[str], float],
    ) -> None:
        super().__init__(sessions, store)
        self.delay_for = delay_for
        self.threads: list[threading.Thread] = []

    def enqueue(self, func: Callable[..., Any] | str, *args: Any, **kwargs: Any) -> str:
        if isinstance(func, str) or func.__name__ != "instruction_job":
            return super().enqueue(func, *args, **kwargs)
        job_id, session_id, text = args[0], args[1], args[2]
        self.instructions.append(text)
        delay = self.delay_for(text)

        def body() -> None:
            time.sleep(delay)
            run_instruction_job(
                job_id,
                session_id=session_id,
                instruction=text,
                sessions=self._sessions,
                deps=mock_deps(),
                queue=self,
            )

        thread = threading.Thread(target=body, daemon=True)
        self.threads.append(thread)
        thread.start()
        return "rq-inline"

    def join(self) -> None:
        for thread in self.threads:
            thread.join(timeout=30)


@dataclass
class Stack:
    transport: TestClientTransport
    queue: TimedQueue
    store: InMemoryObjectStore


WAIT_S = 0.2  # the route's wait in these tests: a job slower than this answers 202


def make_stack(db_path: Path, delay_for: Callable[[str], float]) -> Iterator[Stack]:
    """The real app with a file database (two threads write to it), the fake store and queue."""
    engine = make_engine(f"sqlite:///{db_path}")
    init_db(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)
    store = InMemoryObjectStore()
    queue = TimedQueue(sessions, store, delay_for)
    app.dependency_overrides[deps.get_sessions] = lambda: sessions
    app.dependency_overrides[deps.get_queue] = lambda: queue
    app.dependency_overrides[deps.get_instruction_settings] = lambda: InstructionSettings(
        instruction_wait_s=WAIT_S
    )
    app.dependency_overrides[deps.get_api_settings] = lambda: ApiSettings(
        api_token=SecretStr(TOKEN)
    )
    app.dependency_overrides[deps.get_rate_store] = FakeRedis
    app.dependency_overrides[require_store] = lambda: store
    client = TestClient(app, headers={"Authorization": f"Bearer {TOKEN}"})
    try:
        yield Stack(TestClientTransport(client, store), queue, store)
    finally:
        queue.join()
        app.dependency_overrides.clear()


def read_json(path: Path) -> Any:
    return json.loads(path.read_text())
