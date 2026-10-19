"""The runner against the real app in-process (I10, I3, C2): real answers, real ffmpeg render.

The instruction worker is a thread that waits a chosen delay before running the real job body, so
a step answers 200 (done inside the route's 0.2 s wait) or 202 (polled), and a delay near the wait
can go either way. The runner must end with the same answers whichever way each step went.
"""

import random
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from runner.follow import Poll
from runner.session import load_session, run_session
from tests.fixtures import media
from tests.fixtures.runner import Stack, make_stack

POLL = Poll(interval_s=0.05, timeout_s=30.0)

# Instructions with saved parses that act on the mock transcript (deepgram_sample.json)
EDITS: list[dict[str, Any]] = [
    {"instruction": "Add a caption 'Welcome!' when I say welcome to the channel"},
    {"instruction": "Cut the part about pricing", "answer": "the first one"},
    {"instruction": "Make that caption red"},
    {"instruction": "undo"},
    {"instruction": "Make it 3x faster"},
]


class Delays:
    """What the worker thread waits before each instruction job; swappable mid-test."""

    def __init__(self, choose: Callable[[str], float]) -> None:
        self.choose = choose

    def __call__(self, text: str) -> float:
        return self.choose(text)


@pytest.fixture
def delays() -> Delays:
    return Delays(lambda _: 0.0)


@pytest.fixture
def stack(tmp_path: Path, delays: Delays) -> Iterator[Stack]:
    yield from make_stack(tmp_path / "runner.db", delays)


@pytest.fixture
def session_file(tmp_path: Path, clip_dir: Path) -> Callable[[list[dict[str, Any]]], Path]:
    clip = media.make_tone_clip(clip_dir / "talk.mp4", frames=900, fps=(30000, 1001))

    def write(steps: list[dict[str, Any]]) -> Path:
        path = tmp_path / "session.yaml"
        path.write_text(yaml.safe_dump({"name": "talk", "video": str(clip), "steps": steps}))
        return path

    return write


def go(stack: Stack, path: Path, run_id: str) -> dict[str, Any]:
    return run_session(load_session(path), stack.transport, run_id=run_id, poll=POLL)


def paths(result: dict[str, Any]) -> list[str]:
    """How each reply of each instruction step arrived: '200' or '202'."""
    return [r["path"] for step in result["steps"] for r in step["replies"]]


def answers(result: dict[str, Any]) -> list[tuple[str, str, str]]:
    return [
        (r["status"], r["answer"]["summary"], r["answer"]["timeline_hash"])
        for step in result["steps"]
        for r in step["replies"]
    ]


def test_a_session_whose_instruction_answers_200(
    stack: Stack, session_file: Callable[[list[dict[str, Any]]], Path]
) -> None:
    result = go(stack, session_file(EDITS), "run200")
    assert result["passed"] is True, result["steps"]
    assert set(paths(result)) == {"200"}
    assert [s["status"] for s in result["steps"]] == ["applied"] * 5
    assert result["steps"][1]["answer_sent"] is True


def test_a_session_whose_instruction_answers_202(
    stack: Stack, delays: Delays, session_file: Callable[[list[dict[str, Any]]], Path]
) -> None:
    delays.choose = lambda _: 0.5  # every job outlasts the route's 0.2 s wait
    result = go(stack, session_file(EDITS), "run202")
    assert result["passed"] is True, result["steps"]
    assert set(paths(result)) == {"202"}
    assert all(r["polls"] >= 1 for step in result["steps"] for r in step["replies"])


def test_the_same_step_either_way_gives_the_same_final_answer(
    stack: Stack, delays: Delays, session_file: Callable[[list[dict[str, Any]]], Path]
) -> None:
    path = session_file(EDITS)
    reference = go(stack, path, "ref")  # every step 200
    seen: set[str] = set()
    for seed in range(4):
        rng = random.Random(seed)
        # 0.0 is always a 200 and 0.5 always a 202; 0.18 and 0.22 sit on the wait and race it
        delays.choose = lambda _, rng=rng: rng.choice([0.0, 0.18, 0.22, 0.5])
        result = go(stack, path, f"race{seed}")
        seen.update(paths(result))
        assert result["passed"] is True, (seed, result["steps"])
        assert answers(result) == answers(reference), seed
        assert result["final_timeline_hash"] == reference["final_timeline_hash"], seed
    assert seen == {"200", "202"}  # both paths really happened


def test_the_worked_example_session_renders_and_passes_sync(
    stack: Stack, delays: Delays, session_file: Callable[[list[dict[str, Any]]], Path]
) -> None:
    """Seven edit steps (one with a question and its answer), then render with the sync check."""
    steps: list[dict[str, Any]] = [
        {"instruction": "Add a caption 'Welcome!' when I say welcome to the channel"},
        {"instruction": "Cut the first 10 seconds", "expect": {"length": "0:20"}},  # 30 s clip
        {"instruction": "Cut the part about pricing", "answer": "the second one"},
        {"instruction": "Make it 3x faster"},
        {"instruction": "undo"},
        {"instruction": "redo"},
        {"instruction": "Make that caption red", "expect": {"summary_contains": "'Welcome!'"}},
        {"render": {"preset": "podcast"}, "expect": {"status": "succeeded", "sync": True}},
    ]
    delays.choose = lambda text: 0.5 if text == "undo" else 0.0  # one step polled
    result = go(stack, session_file(steps), "worked")
    assert result["passed"] is True, result["steps"]
    render = result["steps"][-1]
    assert render["kind"] == "render" and render["sync"]["ok"] is True
    assert render["sync"]["expected_frames"] == result["timeline"]["duration"]["out_frames"]
    assert {"output", "manifest"} <= set(render["links"])
