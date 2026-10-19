"""Shared setup for the API and session tests: a ready video, fakes and the mock editing deps."""

import json
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from redis.exceptions import RedisError
from sqlalchemy.orm import Session, sessionmaker

from app.db import TranscriptRecord, Video
from app.decider.mock import MockDecider
from app.engine.apply import Deps
from app.engine.models import ParseContext, ParseResult
from app.jobs.instructions import run_instruction_job
from app.jobs.intake import run_intake, video_id_for
from app.jobs.render import run_render
from app.media.stt import MockSTT
from app.parser import timeexpr
from app.parser.llm import MockParser, Parser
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
        # Instruction jobs are kept apart from `calls`, so every test that counts intake and
        # render jobs still counts only those. `instruction_hook` is what "the worker" does with
        # one: the api fixture runs it at once; a test can swap in a thread, or None (it waits).
        self.instructions: list[tuple[Any, tuple[Any, ...], dict[str, Any]]] = []
        self.instruction_hook: Callable[..., None] | None = None

    def enqueue(self, func: Any, *args: Any, **kwargs: Any) -> str:
        """Like RQ it returns the queued job; an id is enough for a later job to depend on."""
        if getattr(func, "__name__", "") == "instruction_job":
            self.instructions.append((func, args, kwargs))
            if self.instruction_hook is not None:
                self.instruction_hook(*args, **kwargs)
            return f"rq-instruction-{len(self.instructions)}"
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
        self.instructions: list[str] = []  # the text of each instruction job, kept out of `calls`
        self.defer_instructions = False  # True: instruction jobs wait for `run_pending`
        self.pending: list[Callable[[], None]] = []

    def run_pending(self) -> None:
        while self.pending:
            self.pending.pop(0)()

    def enqueue(self, func: Callable[..., Any] | str, *args: Any, **kwargs: Any) -> str:
        if isinstance(func, str):  # a job queued by name (the callback): not run here
            self.calls.append(func.rsplit(".", 1)[-1])
            return "rq-inline"
        if func.__name__ == "instruction_job":
            job_id, session_id, text = args[0], args[1], args[2]
            self.instructions.append(text)

            def run() -> None:
                run_instruction_job(
                    job_id,
                    session_id=session_id,
                    instruction=text,
                    sessions=self._sessions,
                    deps=mock_deps(),
                    queue=self,
                )

            if self.defer_instructions:
                self.pending.append(run)
            else:
                run()
            return "rq-inline"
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
        return "rq-inline"


class GatedParser(Parser):
    """A language-model stand-in that holds every call until the test opens the gate.

    The saved parses answer once it opens, so the Answer is the real one, just late. `fail_with`
    makes the late answer an error instead (the provider going down mid-call).
    """

    def __init__(self, inner: Parser, *, fail_with: Exception | None = None) -> None:
        self.inner = inner
        self.gate = threading.Event()
        self.fail_with = fail_with
        self.calls = 0

    def parse(self, instruction: str, context: ParseContext) -> ParseResult:
        self.calls += 1
        assert self.gate.wait(timeout=10), "the test never opened the gate"
        if self.fail_with is not None:
            raise self.fail_with
        return self.inner.parse(instruction, context)


def gated_deps(*, fail_with: Exception | None = None) -> tuple[Deps, GatedParser]:
    base = mock_deps()
    parser = GatedParser(base.parser, fail_with=fail_with)
    return Deps(
        route=base.route, parser=parser, decider=base.decider, parse_time=base.parse_time
    ), parser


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
