"""Typed "render" through the whole pipeline with real ffmpeg (M5, I3, I7).

upload -> intake (mock STT) -> edit -> typed render -> render job -> download link -> the file.
The queue runs each job body at once, so "wait for completion" is the call returning; a real RQ
worker runs the same two functions.
"""

import json
import subprocess
from collections.abc import Iterator
from fractions import Fraction
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy.orm import sessionmaker

from app.api import deps
from app.api.main import app
from app.api.settings import ApiSettings
from app.api.storage_deps import require_store
from app.db import init_db, make_engine
from app.storage.memory import InMemoryObjectStore
from tests.fixtures import media
from tests.fixtures.api import TOKEN, FakeRedis, InlineQueue, mock_deps

V1 = "/api/v1"
FPS = Fraction(30000, 1001)


@pytest.fixture
def stack() -> Iterator[tuple[TestClient, InMemoryObjectStore, InlineQueue]]:
    engine = make_engine("sqlite://")
    init_db(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)
    store = InMemoryObjectStore()
    queue = InlineQueue(sessions, store)
    app.dependency_overrides[deps.get_sessions] = lambda: sessions
    app.dependency_overrides[deps.get_queue] = lambda: queue
    app.dependency_overrides[deps.get_editing_deps] = mock_deps
    app.dependency_overrides[deps.get_api_settings] = lambda: ApiSettings(
        api_token=SecretStr(TOKEN)
    )
    app.dependency_overrides[deps.get_rate_store] = FakeRedis
    app.dependency_overrides[require_store] = lambda: store
    yield TestClient(app, headers={"Authorization": f"Bearer {TOKEN}"}), store, queue
    app.dependency_overrides.clear()


def duration_s(path: Path) -> float:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return float(out)


def test_typed_render_makes_a_playable_file_that_matches_the_timeline(
    stack: tuple[TestClient, InMemoryObjectStore, InlineQueue], clip_dir: Path, tmp_path: Path
) -> None:
    client, store, queue = stack
    clip = media.make_tone_clip(clip_dir / "talk.mp4", frames=900, fps=(30000, 1001))

    upload = client.post(
        f"{V1}/videos", files={"file": ("talk.mp4", clip.read_bytes(), "video/mp4")}
    )
    intake = client.get(f"{V1}/jobs/{upload.json()['job_id']}").json()
    assert (upload.status_code, intake["status"], intake["progress"]) == (202, "succeeded", 100)

    session_id = client.post(f"{V1}/sessions", json={"video_id": intake["video_id"]}).json()[
        "session_id"
    ]
    edit = client.post(
        f"{V1}/sessions/{session_id}/instructions", json={"instruction": "Cut the first 10 seconds"}
    )
    assert edit.json()["status"] == "applied" and edit.json()["render_job_id"] is None

    typed = client.post(
        f"{V1}/sessions/{session_id}/instructions", json={"instruction": "render it"}
    )

    assert typed.status_code == 200 and typed.json()["action"] == "render"
    job_id = typed.json()["render_job_id"]
    assert queue.calls == ["intake_job", "render_job"]
    job = client.get(typed.headers["location"]).json()
    assert (job["job_id"], job["kind"], job["status"], job["progress"]) == (
        job_id,
        "render",
        "succeeded",
        100,
    )
    assert {"output", "captions_srt", "captions_vtt", "manifest"} <= set(job["links"])

    # retrieve the output through its link and look at the file itself
    output = tmp_path / "output.mp4"
    output.write_bytes(store.get_bytes(job["links"]["output"].removeprefix("memory://")))
    timeline = client.get(f"{V1}/sessions/{session_id}/timeline").json()
    frames = timeline["duration"]["out_frames"]
    assert abs(duration_s(output) - float(frames / FPS)) <= float(1 / FPS)  # within one frame

    manifest = json.loads(store.get_bytes(job["links"]["manifest"].removeprefix("memory://")))
    sync = manifest["sync"]
    assert sync["ok"] is True and sync["limit_frames"] == 1
    assert sync["expected_frames"] == frames and abs(sync["video_frames"] - frames) <= 1
    assert abs(sync["av_offset_frames"]) <= 1 and abs(sync["length_diff_frames"]) <= 1
