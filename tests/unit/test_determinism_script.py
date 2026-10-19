"""scripts/determinism.sh (M4): run the sessions N times (3 by default), compare, exit non-zero on
any difference. The runner is swapped for a fake that writes saved result folders, so this checks
the script's own work: how often it runs, where the runs go, and what its exit code says.
"""

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).parents[2]
SCRIPT = ROOT / "scripts" / "determinism.sh"

FAKE_RUNNER = """
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
out = Path(args[args.index("--out") + 1])
assert args[args.index("--base-url") + 1] == "http://api.test"
calls = Path(os.environ["FAKE_CALLS"])
number = len(calls.read_text().splitlines()) + 1 if calls.exists() else 1
calls.write_text(calls.read_text() + " ".join(args) + "\\n" if calls.exists() else " ".join(args) + "\\n")
odd = os.environ.get("FAKE_ODD_RUN") == str(number)
h = ("f" if odd else "a") * 64
(out / "talk").mkdir(parents=True)
step = {"n": 1, "kind": "instruction", "timeline_hash": h, "replies": [{"path": "200"}], "passed": True}
result = {"session": "talk", "passed": True, "steps": [step], "final_timeline_hash": h, "error": None}
(out / "talk" / "results.json").write_text(json.dumps(result))
(out / "summary.json").write_text(json.dumps({"passed": True, "sessions": [{"session": "talk", "passed": True}]}))
"""


def run_script(tmp_path: Path, **env: str) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    fake = tmp_path / "fake_runner.py"
    fake.write_text(FAKE_RUNNER)
    calls = tmp_path / "calls.txt"
    full = {
        **os.environ,
        "RUNNER": f"{sys.executable} {fake}",
        "PYTHON": sys.executable,
        "RESULTS_DIR": str(tmp_path / "results"),
        "FAKE_CALLS": str(calls),
        **env,
    }
    done = subprocess.run(
        ["bash", str(SCRIPT), "sessions", "--base-url", "http://api.test"],
        check=False,
        cwd=ROOT,
        env=full,
        capture_output=True,
        text=True,
        timeout=60,
    )
    return done, calls.read_text().splitlines() if calls.exists() else []


def test_equal_runs_exit_0_after_three_runs_by_default(tmp_path: Path) -> None:
    done, calls = run_script(tmp_path)
    assert done.returncode == 0, done.stdout + done.stderr
    assert len(calls) == 3
    outs = [c.split("--out ")[1].split()[0] for c in calls]
    assert [Path(o).name for o in outs] == ["run_1", "run_2", "run_3"]
    assert len({Path(o).parent for o in outs}) == 1  # all three runs in one folder
    assert all(c.startswith("sessions ") for c in calls)
    assert "SAME" in done.stdout


def test_one_different_run_exits_1(tmp_path: Path) -> None:
    done, calls = run_script(tmp_path, FAKE_ODD_RUN="2")
    assert done.returncode == 1 and len(calls) == 3
    assert "DIFFERENT talk step 1" in done.stdout


def test_runs_can_be_set(tmp_path: Path) -> None:
    done, calls = run_script(tmp_path, RUNS="5")
    assert done.returncode == 0 and len(calls) == 5


def test_a_missing_base_url_is_a_usage_error(tmp_path: Path) -> None:
    done = subprocess.run(
        ["bash", str(SCRIPT), "sessions"],
        check=False,
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 2 and "--base-url" in done.stderr
