"""python -m runner.determinism <run folder> <run folder> [...]: did every run give the same timelines?

Compares the runner's result folders: every session's final timeline_hash and every step's
timeline_hash, across all runs. Exit 0 when they all agree, 1 on any difference (or a failed or
missing run), 2 when fewer than two runs are given. It also prints how each reply arrived (200 or
202) per run, so runs whose delivery paths differed but whose hashes agree are visible.
"""

import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class Difference:
    session: str  # "*" when the whole run is unusable
    step: int | None  # None: about the session as a whole
    what: str  # "hash", "final hash", "steps", "missing", "failed", "no summary.json"
    detail: str


def _load(run_dir: Path) -> dict[str, dict[str, Any]] | None:
    """session name -> results.json, or None when the folder is not a runner result."""
    summary = run_dir / "summary.json"
    if not summary.is_file():
        return None
    rows = json.loads(summary.read_text())["sessions"]
    return {
        row["session"]: json.loads((run_dir / row["session"] / "results.json").read_text())
        for row in rows
    }


def _step_hashes(result: dict[str, Any]) -> dict[int, str | None]:
    return {s["n"]: s.get("timeline_hash") for s in result["steps"] if s["kind"] == "instruction"}


def compare_runs(run_dirs: list[Path]) -> list[Difference]:
    differences: list[Difference] = []
    runs: list[tuple[str, dict[str, dict[str, Any]]]] = []
    for run_dir in run_dirs:
        loaded = _load(run_dir)
        if loaded is None:
            differences.append(Difference("*", None, "no summary.json", str(run_dir)))
        else:
            runs.append((run_dir.name, loaded))
    if differences:
        return differences

    names = sorted({name for _, sessions in runs for name in sessions})
    for name in names:
        present = [(label, sessions[name]) for label, sessions in runs if name in sessions]
        if len(present) < len(runs):
            missing = [label for label, sessions in runs if name not in sessions]
            differences.append(Difference(name, None, "missing", f"not in {', '.join(missing)}"))
            continue
        failed = [label for label, result in present if not result.get("passed")]
        if failed:  # a hash from a failed run proves nothing
            differences.append(Difference(name, None, "failed", f"failed in {', '.join(failed)}"))
            continue
        first_label, first = present[0]
        want = _step_hashes(first)
        for label, result in present[1:]:
            got = _step_hashes(result)
            if sorted(got) != sorted(want):
                differences.append(
                    Difference(name, None, "steps", f"{first_label} and {label} differ")
                )
                continue
            for n in sorted(want):
                if got[n] != want[n]:
                    detail = f"{first_label} {want[n]} vs {label} {got[n]}"
                    differences.append(Difference(name, n, "hash", detail))
            if result["final_timeline_hash"] != first["final_timeline_hash"]:
                detail = (
                    f"{first_label} {first['final_timeline_hash']} "
                    f"vs {label} {result['final_timeline_hash']}"
                )
                differences.append(Difference(name, None, "final hash", detail))
    return differences


def delivery_table(run_dirs: list[Path]) -> list[str]:
    """'<session> step <n>: 200 202 200' (one column per run; a step's replies joined by '+')."""
    loaded = [r for r in (_load(d) for d in run_dirs) if r is not None]
    lines = []
    for name in sorted({n for sessions in loaded for n in sessions}):
        steps = sorted({s["n"] for r in loaded if name in r for s in r[name]["steps"]})
        for n in steps:
            cells = []
            for sessions in loaded:
                found = [s for s in sessions.get(name, {}).get("steps", []) if s["n"] == n]
                replies = found[0].get("replies") if found else None
                if replies is None:  # a render step: one POST, its own path
                    cells.append(found[0].get("path", "-") if found else "-")
                else:
                    cells.append("+".join(r["path"] for r in replies))
            lines.append(f"{name} step {n}: {' '.join(cells)}")
    return lines


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    run_dirs = [Path(a) for a in args]
    if len(run_dirs) < 2:
        print("give at least two run folders to compare", file=sys.stderr)
        return 2
    print("how each reply arrived, one column per run:")
    for line in delivery_table(run_dirs):
        print(f"  {line}")
    differences = compare_runs(run_dirs)
    for d in differences:
        where = d.session if d.step is None else f"{d.session} step {d.step}"
        print(f"DIFFERENT {where}: {d.what}: {d.detail}")
    if differences:
        return 1
    print(f"SAME: every timeline_hash agrees across {len(run_dirs)} runs")
    return 0


if __name__ == "__main__":
    sys.exit(main())
