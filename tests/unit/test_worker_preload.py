"""The RQ worker preloads the job modules, so a job does not pay to import the application (I3).

RQ forks a fresh work-horse process for every job. Anything the parent imported before the fork is
already there; anything the child imports is thrown away with it. Measured on the dev stack, importing
`app.jobs.instructions` alone cost 0.68 s per job, most of the 1.8 s an instruction route waits.

The price is process isolation: the modules are shared by every job instead of loaded fresh, so
module-level state lives as long as the worker. That is acceptable only while nothing process-wide
(a database engine, a Redis connection, a cached client) is built before the fork, because a
connection opened in the parent would be shared by every child. These tests hold that line.
"""

import ast
import json
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).parents[2]
JOBS = ROOT / "app" / "jobs"


def imported_after_loading_worker_settings() -> dict[str, object]:
    """What a fresh interpreter has loaded, and what it has cached, after `import app.worker_settings`."""
    program = (
        "import sys, json, functools\n"
        "import app.worker_settings\n"
        "modules = sorted(m for m in sys.modules if m.startswith('app.'))\n"
        "caches = {}\n"
        "for name in modules:\n"
        "    for attr, obj in vars(sys.modules[name]).items():\n"
        "        if hasattr(obj, 'cache_info') and hasattr(obj, 'cache_clear'):\n"
        "            caches[name + '.' + attr] = obj.cache_info().currsize\n"
        "print(json.dumps({'modules': modules, 'caches': caches}))\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", program],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
        timeout=120,
    )
    loaded: dict[str, object] = json.loads(done.stdout.splitlines()[-1])
    return loaded


def entry_point_modules() -> set[str]:
    """Every module under app/jobs that defines a `*_job` function: what the queue can run."""
    found = set()
    for path in sorted(JOBS.glob("*.py")):
        tree = ast.parse(path.read_text())
        if any(
            isinstance(node, ast.FunctionDef) and node.name.endswith("_job") for node in tree.body
        ):
            found.add(f"app.jobs.{path.stem}")
    return found


def test_the_scan_finds_the_job_modules_it_is_meant_to() -> None:
    assert {
        "app.jobs.intake",
        "app.jobs.fetch",
        "app.jobs.render",
        "app.jobs.callbacks",
        "app.jobs.instructions",
    } <= entry_point_modules()


def test_importing_the_worker_settings_loads_every_module_the_queue_runs() -> None:
    loaded = set(imported_after_loading_worker_settings()["modules"])  # type: ignore[call-overload]

    assert entry_point_modules() <= loaded, "a job module is missing from app/worker_settings.py"


def test_preloading_builds_no_engine_no_connection_and_no_cached_client() -> None:
    caches = imported_after_loading_worker_settings()["caches"]

    assert caches, "the scan found no cached factory at all: it is not looking properly"
    assert {name: size for name, size in caches.items() if size} == {}  # type: ignore[attr-defined]


def test_the_compose_worker_command_uses_the_preload_module() -> None:
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text())

    command = compose["services"]["worker"]["command"]

    assert "rq worker" in command and "-c app.worker_settings" in command
