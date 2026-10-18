"""Shared setup for the API and session tests: a ready video, fakes and the mock editing deps."""

import json
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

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
DURATION_MS = 30_000


class FakeQueue:
    def __init__(self) -> None:
        self.calls: list[tuple[Callable[..., Any], tuple[Any, ...], dict[str, Any]]] = []

    def enqueue(self, func: Callable[..., Any], *args: Any, **kwargs: Any) -> None:
        self.calls.append((func, args, kwargs))


class InlineQueue:
    """Runs each job the moment it is queued, with the real job bodies and the mock STT.

    A real RQ worker needs Redis; the bodies are the same functions it would call, so this is
    the whole pipeline minus the process boundary. `calls` lists what was queued, in order.
    """

    def __init__(self, sessions: sessionmaker[Session], store: ObjectStore) -> None:
        self._sessions = sessions
        self._store = store
        self.calls: list[str] = []

    def enqueue(self, func: Callable[..., Any], *args: Any, **kwargs: Any) -> None:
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
