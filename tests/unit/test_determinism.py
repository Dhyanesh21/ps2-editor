"""Determinism across runs (M4): the same sessions run N times give the same timeline hashes.

The hash comes from replaying the resolved history, so how an answer was delivered (200 inside
the route's wait, or 202 and a poll) must not change it.
"""

import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from runner.determinism import compare_runs, main
from runner.follow import Poll
from runner.session import find_sessions, run
from tests.fixtures import media
from tests.fixtures.runner import Stack, make_stack


def step(n: int, timeline_hash: str | None, path: str = "200") -> dict[str, Any]:
    return {
        "n": n,
        "kind": "instruction",
        "status": "applied",
        "timeline_hash": timeline_hash,
        "replies": [{"path": path, "status": "applied"}],
        "passed": True,
    }


def write_run(
    root: Path, name: str, sessions: dict[str, list[dict[str, Any]]], passed: bool = True
) -> Path:
    folder = root / name
    rows = []
    for session, steps in sessions.items():
        (folder / session).mkdir(parents=True)
        hashes = [s["timeline_hash"] for s in steps if s.get("timeline_hash")]
        result = {
            "session": session,
            "passed": passed,
            "steps": steps,
            "final_timeline_hash": hashes[-1] if hashes else None,
            "error": None,
        }
        (folder / session / "results.json").write_text(json.dumps(result))
        rows.append({"session": session, "passed": passed})
    (folder / "summary.json").write_text(json.dumps({"passed": passed, "sessions": rows}))
    return folder


GOOD = {"one": [step(1, "a" * 64), step(2, "b" * 64)], "two": [step(1, "c" * 64)]}


def test_identical_runs_pass(tmp_path: Path) -> None:
    runs = [write_run(tmp_path, f"run_{i}", GOOD) for i in range(3)]
    assert compare_runs(runs) == []
    assert main([str(r) for r in runs]) == 0


def test_one_differing_step_hash_fails_and_names_session_and_step(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    changed = {"one": [step(1, "a" * 64), step(2, "f" * 64)], "two": GOOD["two"]}
    runs = [
        write_run(tmp_path, "run_1", GOOD),
        write_run(tmp_path, "run_2", changed),
        write_run(tmp_path, "run_3", GOOD),
    ]
    differences = compare_runs(runs)
    assert {(d.session, d.step) for d in differences} == {("one", 2), ("one", None)}
    assert main([str(r) for r in runs]) == 1
    assert "one" in capsys.readouterr().out


def test_an_earlier_step_differing_is_caught_even_when_the_final_hash_agrees(
    tmp_path: Path,
) -> None:
    detour = {"one": [step(1, "e" * 64), step(2, "b" * 64)], "two": GOOD["two"]}
    runs = [write_run(tmp_path, "run_1", GOOD), write_run(tmp_path, "run_2", detour)]
    assert [(d.session, d.step) for d in compare_runs(runs)] == [("one", 1)]


def test_a_session_missing_from_one_run_fails(tmp_path: Path) -> None:
    runs = [
        write_run(tmp_path, "run_1", GOOD),
        write_run(tmp_path, "run_2", {"one": GOOD["one"]}),
    ]
    differences = compare_runs(runs)
    assert [(d.session, d.what) for d in differences] == [("two", "missing")]


def test_a_failed_run_is_never_reported_as_deterministic(tmp_path: Path) -> None:
    runs = [
        write_run(tmp_path, "run_1", GOOD),
        write_run(tmp_path, "run_2", GOOD, passed=False),
    ]
    assert {d.what for d in compare_runs(runs)} == {"failed"}
    assert main([str(r) for r in runs]) == 1


def test_a_folder_that_is_not_a_run_fails(tmp_path: Path) -> None:
    (tmp_path / "empty").mkdir()
    runs = [write_run(tmp_path, "run_1", GOOD), tmp_path / "empty"]
    assert [d.what for d in compare_runs(runs)] == ["no summary.json"]


def test_fewer_than_two_runs_cannot_show_anything(tmp_path: Path) -> None:
    assert main([str(write_run(tmp_path, "run_1", GOOD))]) == 2


def test_the_report_shows_how_each_reply_arrived(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    by_poll = {"one": [step(1, "a" * 64, "202"), step(2, "b" * 64)], "two": GOOD["two"]}
    runs = [write_run(tmp_path, "run_1", GOOD), write_run(tmp_path, "run_2", by_poll)]
    assert main([str(r) for r in runs]) == 0
    out = capsys.readouterr().out
    assert "one step 1: 200 202" in out


# --- against the real app: the hash does not care how the answer arrived -------------------

EDITS: list[dict[str, Any]] = [
    {"instruction": "Add a caption 'Welcome!' when I say welcome to the channel"},
    {"instruction": "Cut the part about pricing", "answer": "the first one"},
    {"instruction": "Make that caption red"},
    {"instruction": "undo"},
    {"instruction": "Make it 3x faster"},
]


class Shapes:
    """Per run, which instructions outlast the route's 0.2 s wait (202) and which do not (200)."""

    def __init__(self) -> None:
        self.slow: Callable[[int, str], bool] = lambda i, text: False
        self.count = 0

    def __call__(self, text: str) -> float:
        self.count += 1
        return 0.5 if self.slow(self.count, text) else 0.0


@pytest.fixture
def shapes() -> Shapes:
    return Shapes()


@pytest.fixture
def stack(tmp_path: Path, shapes: Shapes) -> Iterator[Stack]:
    yield from make_stack(tmp_path / "det.db", shapes)


def test_same_hash_across_runs_whose_delivery_paths_differed(
    tmp_path: Path, clip_dir: Path, stack: Stack, shapes: Shapes
) -> None:
    clip = media.make_tone_clip(clip_dir / "det.mp4", frames=900, fps=(30000, 1001))
    folder = tmp_path / "sessions"
    folder.mkdir()
    (folder / "talk.yaml").write_text(
        yaml.safe_dump({"name": "talk", "video": str(clip), "steps": EDITS})
    )
    poll = Poll(interval_s=0.05, timeout_s=30.0)
    plans: list[Callable[[int, str], bool]] = [
        lambda i, text: False,  # every reply 200
        lambda i, text: True,  # every reply 202
        lambda i, text: i % 2 == 0,  # alternating
    ]
    runs = []
    for number, plan in enumerate(plans, start=1):
        shapes.slow, shapes.count = plan, 0
        out = tmp_path / "results" / f"run_{number}"
        summary = run(find_sessions(folder), stack.transport, out, run_id=f"det{number}", poll=poll)
        assert summary["passed"] is True
        runs.append(out)

    delivered = []
    for out in runs:
        result = json.loads((out / "talk" / "results.json").read_text())
        delivered.append([r["path"] for s in result["steps"] for r in s["replies"]])
    assert delivered[0] == ["200"] * 6 and delivered[1] == ["202"] * 6
    assert len(set(map(tuple, delivered))) == 3  # three different delivery paths
    assert compare_runs(runs) == []  # and one timeline
