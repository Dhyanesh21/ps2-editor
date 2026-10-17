# IncuBrix PS2: prompt-based video editing engine

Turns typed instructions into exact, reversible edits on a talking-head video and renders the result.
Brief requirement IDs (M1–M8, C1–C3, A1a–A4, O1a–O4, I1–I10) are used in test names, commits and evidence.

## Commands
- Start everything: `docker compose up -d`
- All tests, no API keys needed: `make test` (pytest; mock STT and LLM adapters)
- One test: `pytest tests/unit/test_replay.py -k worked_example`
- Session runner: `python -m runner sessions/worked_example.yaml --base-url http://localhost:8000`
- Export API contract: `make openapi` (writes openapi.yaml; contract test fails if it drifts)
- Lint and types: `make lint` (ruff check + ruff format --check + mypy --strict on app/engine/ only)

## Engineering conventions
- Type hints everywhere; `mypy --strict` must pass on `app/engine/`.
- Conventional commits naming requirement IDs: `feat(engine): restore toggles one group [M6]`.
- A big design choice gets a one-page ADR in `docs/decisions/` (template: 0000-template.md).
- Keep it simple: no new layers, frameworks or services without an ADR saying why.

## Architecture rules (do not break)
- `app/engine/` is PURE: no network, disk, clock, randomness, env vars or logging side effects. Input in, timeline out.
- The original upload is never modified. Every edit is an EditGroup in the history; undo/redo/restore toggle groups, never delete them.
- The LLM only returns Intents (`parser/` schema). Resolving targets, validating and applying is our code. The LLM never computes times.
- Store positions as integer milliseconds in ORIGINAL time or as word IDs. Output times are always computed by replay. Never store output times in history.
- Frames: exact fraction fps (`Fraction(30000, 1001)`), round half up ONCE per segment edge. Never Python `round()`, never float speeds (use num/den).
- Timeline hash = sha256 of canonical JSON (sorted keys, no spaces). No UUIDs, timestamps or random values inside a timeline.
- Every Operation carries a `why` (Provenance). Summaries come from templates, never from the LLM.
- Time policy: user times are CURRENT edited time unless they say "original". Every answer states `time_policy`.
- All external services (Deepgram, LLM, Jev) sit behind adapters chosen by config, each with a mock.
- Error codes are UPPER_SNAKE_CASE and must be listed in README's error table when added.

## Decisions already made (see docs/decisions/)
Deepgram default STT (+ local faster-whisper adapter), LLM parser + decider interface (Jev optional), Postgres,
RQ + Redis, SeaweedFS locally / AWS S3 on EC2, Redis 7.2 (licenses: ADR-0001), one ffmpeg filter graph per render, ASS captions burned in + SRT/VTT, speed limits 0.25x–4x,
"later speed wins" unless the user says "faster/more", silences shortened to 250 ms, captions hidden (not deleted) when their words are cut.

