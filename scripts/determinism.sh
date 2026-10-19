#!/usr/bin/env bash
# Run every session RUNS times (default 3) and compare the timeline hashes (M4).
#
#   scripts/determinism.sh [sessions/] --base-url http://localhost:8000
#
# Each run gets new Idempotency-Keys, so the server really does the work again instead of
# replaying run 1. Exit 0 when every timeline_hash agrees, 1 on any difference or failed run,
# 2 on a usage error. All runs land in one folder: $RESULTS_DIR/determinism_<time>/run_<i>/.
set -euo pipefail

PYTHON="${PYTHON:-python3}"
RUNNER="${RUNNER:-$PYTHON -m runner}"
RUNS="${RUNS:-3}"
RESULTS_DIR="${RESULTS_DIR:-results}"

sessions="sessions"
base_url=""
while [ $# -gt 0 ]; do
  case "$1" in
    --base-url) base_url="${2:-}"; shift 2 ;;
    -h|--help) sed -n '2,9p' "$0"; exit 0 ;;
    *) sessions="$1"; shift ;;
  esac
done
if [ -z "$base_url" ]; then
  echo "usage: scripts/determinism.sh [sessions/] --base-url URL" >&2
  exit 2
fi

out="$RESULTS_DIR/determinism_$(date -u +%Y%m%dT%H%M%SZ)"
runs=()
for i in $(seq 1 "$RUNS"); do
  echo "run $i of $RUNS -> $out/run_$i"
  # a failing session does not stop the loop: the compare reports it as a failed run
  $RUNNER "$sessions" --base-url "$base_url" --out "$out/run_$i" || echo "run $i had failures"
  runs+=("$out/run_$i")
done
exec $PYTHON -m runner.determinism "${runs[@]}"
