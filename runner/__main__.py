"""python -m runner <session.yaml | folder> --base-url URL [--out results/<run_id>/]

Runs each session against the API and writes every result of the run to one folder (I10).
Exit 0 when every session passes, 1 when one fails, 2 when the command itself is wrong.
"""

import argparse
import os
import secrets
import sys
from datetime import UTC, datetime
from pathlib import Path

from runner.follow import Poll
from runner.http import UrllibTransport
from runner.session import find_sessions, run


def _token(given: str | None) -> str | None:
    """--token, else API_TOKEN from the environment, else from ./.env (as compose reads it)."""
    if given:
        return given
    if os.environ.get("API_TOKEN"):
        return os.environ["API_TOKEN"]
    for name in (".env", ".env.example"):
        try:
            lines = Path(name).read_text().splitlines()
        except OSError:
            continue
        for line in lines:
            key, _, value = line.partition("=")
            if key.strip() == "API_TOKEN" and value.strip():
                return value.strip().strip("\"'")
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m runner", description=__doc__.splitlines()[0])
    parser.add_argument("target", type=Path, help="a session .yaml file or a folder of them")
    parser.add_argument("--base-url", required=True, help="e.g. http://localhost:8000")
    parser.add_argument("--out", type=Path, help="the run's folder (default results/<run_id>/)")
    parser.add_argument("--token", help="the API token (default: API_TOKEN, then .env)")
    parser.add_argument("--poll-s", type=float, default=1.0, help="seconds between job polls")
    parser.add_argument("--timeout-s", type=float, default=1800.0, help="give up on a job after")
    parser.add_argument("--retries", type=int, default=2, help="resends of a retryable error")
    parser.add_argument(
        "--busy-retries", type=int, default=3, help="resends when the language model is busy"
    )
    parser.add_argument("--busy-wait-s", type=float, default=30.0, help="wait before each one")
    args = parser.parse_args(argv)

    paths = find_sessions(args.target)
    if not paths:
        print(f"no session files in {args.target}", file=sys.stderr)
        return 2
    token = _token(args.token)
    if token is None:
        print("no API token: pass --token or set API_TOKEN", file=sys.stderr)
        return 2
    run_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "-" + secrets.token_hex(3)
    out = args.out or Path("results") / run_id
    summary = run(
        paths,
        UrllibTransport(args.base_url, token),
        out,
        run_id=run_id,
        poll=Poll(interval_s=args.poll_s, timeout_s=args.timeout_s),
        retries=args.retries,
        busy_retries=args.busy_retries,
        busy_wait_s=args.busy_wait_s,
    )
    for row in summary["sessions"]:
        mark = "PASS" if row["passed"] else "FAIL"
        failed = f" failed steps {row['failed_steps']}" if row["failed_steps"] else ""
        error = f" error {row['error']['code']}" if row["error"] else ""
        print(f"{mark} {row['session']} hash {row['final_timeline_hash']}{failed}{error}")
    print(f"results: {out}")
    return 0 if summary["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
