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
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy.orm import sessionmaker

from app.api import deps
from app.api.main import app
from app.api.settings import ApiSettings
from app.api.storage_deps import require_store
from app.db import init_db, make_engine
from app.jobs.instructions import InstructionSettings
from app.storage.memory import InMemoryObjectStore
from tests.fixtures import media
from tests.fixtures.api import TOKEN, FakeRedis, InlineQueue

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
    app.dependency_overrides[deps.get_instruction_settings] = lambda: InstructionSettings(
        instruction_wait_s=0.2
    )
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


def test_two_edits_an_undo_and_an_explicit_render_with_a_safe_retry(
    stack: tuple[TestClient, InMemoryObjectStore, InlineQueue], clip_dir: Path, tmp_path: Path
) -> None:
    """The whole journey with the mock parser: no key, no network, one real ffmpeg render."""
    client, store, queue = stack
    clip = media.make_tone_clip(clip_dir / "journey.mp4", frames=900, fps=(30000, 1001))
    upload = client.post(
        f"{V1}/videos", files={"file": ("journey.mp4", clip.read_bytes(), "video/mp4")}
    )
    video_id = client.get(f"{V1}/jobs/{upload.json()['job_id']}").json()["video_id"]
    session_id = client.post(f"{V1}/sessions", json={"video_id": video_id}).json()["session_id"]

    def say(text: str) -> dict[str, Any]:
        reply = client.post(f"{V1}/sessions/{session_id}/instructions", json={"instruction": text})
        return settled(client, reply)  # 200, or 202 and the job's result: both are the answer

    def out_frames() -> int:
        timeline = client.get(f"{V1}/sessions/{session_id}/timeline").json()
        return int(timeline["duration"]["out_frames"])

    start = out_frames()
    assert say("Cut the first 10 seconds")["status"] == "applied"
    after_cut = out_frames()
    assert say("Make it 3x faster")["status"] == "applied"
    after_speed = out_frames()
    assert say("Undo")["status"] == "applied"

    assert start > after_cut > after_speed  # each edit changed the length, in the expected order
    assert out_frames() == after_cut  # the undo took the speed-up back, and only that
    history = client.get(f"{V1}/sessions/{session_id}/history").json()
    assert len(history["groups"]) == 2  # the undone group is kept, never deleted

    retry = {"Idempotency-Key": "journey-render-1"}
    first = client.post(f"{V1}/sessions/{session_id}/render", headers=retry)
    again = client.post(f"{V1}/sessions/{session_id}/render", headers=retry)
    assert first.status_code == again.status_code == 202
    assert again.json() == first.json() and again.headers["Idempotent-Replayed"] == "true"
    assert queue.calls == ["intake_job", "render_job"]  # one render for two identical requests

    job = client.get(first.headers["location"]).json()
    assert job["status"] == "succeeded" and {"output", "manifest"} <= set(job["links"])
    output = tmp_path / "journey.mp4"
    output.write_bytes(store.get_bytes(job["links"]["output"].removeprefix("memory://")))
    assert abs(duration_s(output) - float(after_cut / FPS)) <= float(1 / FPS)


def settled(client: TestClient, reply: Any) -> dict[str, Any]:
    """The answer to an instruction, whichever of its two shapes it came in.

    200: the answer itself. 202: the job outlasted the wait, so poll it like any job and take its
    `result`. The same test code then follows both paths.
    """
    assert reply.status_code in (200, 202), reply.text
    if reply.status_code == 200:
        answer: dict[str, Any] = reply.json()
        return answer
    job = client.get(reply.headers["Location"]).json()
    assert job["status"] == "succeeded" and job["kind"] == "instruction", job
    result: dict[str, Any] = job["result"]
    return result


def test_both_shapes_of_an_instruction_answer_lead_to_the_same_render(
    stack: tuple[TestClient, InMemoryObjectStore, InlineQueue], clip_dir: Path, tmp_path: Path
) -> None:
    """Quick: 200 with the answer. Held past the wait: 202, then the job's result. One timeline."""
    client, store, queue = stack
    clip = media.make_tone_clip(clip_dir / "shapes.mp4", frames=900, fps=(30000, 1001))
    upload = client.post(
        f"{V1}/videos", files={"file": ("shapes.mp4", clip.read_bytes(), "video/mp4")}
    )
    video_id = client.get(f"{V1}/jobs/{upload.json()['job_id']}").json()["video_id"]
    session_id = client.post(f"{V1}/sessions", json={"video_id": video_id}).json()["session_id"]
    url = f"{V1}/sessions/{session_id}/instructions"

    quick = client.post(url, json={"instruction": "Cut the first 10 seconds"})
    assert quick.status_code == 200  # the worker ended it inside the wait
    assert settled(client, quick)["status"] == "applied"
    after_cut = client.get(f"{V1}/sessions/{session_id}/timeline").json()["duration"]["out_frames"]

    queue.defer_instructions = True  # now the worker is busy: the job waits past the 0.2 s
    held = client.post(url, json={"instruction": "Make it 3x faster"})
    assert held.status_code == 202
    assert held.json()["status"] == "queued" and held.headers["Location"].startswith(f"{V1}/jobs/")
    assert client.get(held.headers["Location"]).json()["result"] is None  # not done yet
    assert (
        client.get(f"{V1}/sessions/{session_id}/timeline").json()["duration"]["out_frames"]
        == after_cut
    )  # nothing was applied while it waited
    queue.run_pending()
    assert settled(client, held)["status"] == "applied"
    after_speed = client.get(f"{V1}/sessions/{session_id}/timeline").json()["duration"][
        "out_frames"
    ]
    assert after_speed < after_cut

    typed = client.post(url, json={"instruction": "render it"})  # 202 again: the render starts
    assert typed.status_code == 202 and queue.calls == ["intake_job"]  # inside the job, later
    queue.run_pending()
    result = settled(client, typed)
    assert result["action"] == "render" and queue.calls == ["intake_job", "render_job"]
    job = client.get(f"{V1}/jobs/{result['render_job_id']}").json()
    assert job["status"] == "succeeded" and {"output", "manifest"} <= set(job["links"])
    output = tmp_path / "shapes.mp4"
    output.write_bytes(store.get_bytes(job["links"]["output"].removeprefix("memory://")))
    assert abs(duration_s(output) - float(after_speed / FPS)) <= float(1 / FPS)
