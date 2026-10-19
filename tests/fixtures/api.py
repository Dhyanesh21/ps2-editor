"""Shared setup for the API and session tests: a ready video, fakes and the mock editing deps."""

import json
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from redis.exceptions import RedisError
from sqlalchemy.orm import Session, sessionmaker

from app.db import TranscriptRecord, Video
from app.decider.mock import MockDecider
from app.engine.apply import Deps
from app.jobs.intake import run_intake, video_id_for
from app.jobs.render import run_render
from app.media.stt import MockSTT
from app.parser import timeexpr
from app.parser.llm import MockParser
from app.parser.router import route
from app.storage.base import ObjectStore

PARSES = Path(__file__).parent / "parses"
DEEPGRAM_SAMPLE = Path(__file__).parent / "deepgram_sample.json"
SHA = "ab" * 32
TOKEN = "tok-test-7f3a9c1e5b2d4a60"  # the API token the api fixture configures
CALLBACK_KEY = "cb-key-9d41e7a05c33b218"  # the HMAC key for signed callbacks
DURATION_MS = 30_000


class FakeQueue:
    def __init__(self) -> None:
        # func is a function, or a dotted path when the queue is told by name (callbacks)
        self.calls: list[tuple[Any, tuple[Any, ...], dict[str, Any]]] = []
        self.returned: list[str] = []  # the id each enqueue handed back, in order

    def enqueue(self, func: Any, *args: Any, **kwargs: Any) -> str:
        """Like RQ it returns the queued job; an id is enough for a later job to depend on."""
        self.calls.append((func, args, kwargs))
        self.returned.append(f"rq-job-{len(self.calls)}")
        return self.returned[-1]

    def named(self, name: str) -> list[tuple[Any, tuple[Any, ...], dict[str, Any]]]:
        """The calls to the job called `name`, whether queued as a function or as a dotted path."""
        return [
            call for call in self.calls if getattr(call[0], "__name__", str(call[0])).endswith(name)
        ]


class FakeRedis:
    """The two commands the rate limiter uses, held in a dict. `down` makes every call fail."""

    def __init__(self) -> None:
        self.counts: dict[str, int] = {}
        self.expiries: dict[str, int] = {}
        self.down = False

    def ping(self) -> bool:
        if self.down:
            raise RedisError("connection refused")
        return True

    def incr(self, key: str) -> int:
        if self.down:
            raise RedisError("connection refused")
        self.counts[key] = self.counts.get(key, 0) + 1
        return self.counts[key]

    def expire(self, key: str, seconds: int) -> bool:
        if self.down:
            raise RedisError("connection refused")
        self.expiries[key] = seconds
        return True


class ReadyStore:
    """What /ready needs from storage: `ensure_bucket`, which can fail, or hang for `delay_s`."""

    def __init__(self) -> None:
        self.error: Exception | None = None
        self.delay_s = 0.0
        self.calls = 0

    def ensure_bucket(self) -> None:
        self.calls += 1
        if self.delay_s:
            time.sleep(self.delay_s)
        if self.error is not None:
            raise self.error


class InlineQueue:
    """Runs each job the moment it is queued, with the real job bodies and the mock STT.

    A real RQ worker needs Redis; the bodies are the same functions it would call, so this is
    the whole pipeline minus the process boundary. `calls` lists what was queued, in order.
    """

    def __init__(self, sessions: sessionmaker[Session], store: ObjectStore) -> None:
        self._sessions = sessions
        self._store = store
        self.calls: list[str] = []

    def enqueue(self, func: Callable[..., Any] | str, *args: Any, **kwargs: Any) -> None:
        if isinstance(func, str):  # a job queued by name (the callback): not run here
            self.calls.append(func.rsplit(".", 1)[-1])
            return
        self.calls.append(func.__name__)
        with tempfile.TemporaryDirectory() as work_dir:
            if func.__name__ == "intake_job":
                run_intake(
                    args[0],
                    session_factory=self._sessions,
                    store=self._store,
                    stt=MockSTT(DEEPGRAM_SAMPLE),
                    work_dir=Path(work_dir),
                )
            elif func.__name__ == "render_job":
                run_render(
                    args[0],
                    args[1],
                    session_factory=self._sessions,
                    store=self._store,
                    work_dir=Path(work_dir),
                )
            else:
                raise AssertionError(f"InlineQueue does not run {func.__name__}")


def mock_deps() -> Deps:
    """The real router and time reader with the saved-parse mock: no key, no network."""
    return Deps(
        route=route,
        parser=MockParser(PARSES),
        decider=MockDecider(),
        parse_time=timeexpr.parse,
    )


def seed_ready_video(
    sessions: sessionmaker[Session], *, sha: str = SHA, with_probe: bool = True
) -> str:
    """A video that finished intake: a Video row and a TranscriptRecord, as run_intake leaves them."""
    transcript = MockSTT(DEEPGRAM_SAMPLE).transcribe(Path("unused.wav"))
    document: dict[str, Any] = {
        "words": json.loads(transcript.canonical_json()),
        "warnings": [],
        "silences": [],
    }
    if with_probe:
        document["probe"] = {"width": 1280, "height": 720, "has_audio": True}
    video_id = video_id_for(sha)
    with sessions() as session:
        session.add(
            Video(
                id=video_id,
                sha256=sha,
                duration_ms=DURATION_MS,
                fps_num=30000,
                fps_den=1001,
                status="ready",
            )
        )
        session.add(TranscriptRecord(video_id=video_id, json=document))
        session.commit()
    return video_id
