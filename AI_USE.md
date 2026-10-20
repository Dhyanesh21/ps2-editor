# AI Use

## Tools
- **Claude (chat):** research, design docs, CLAUDE.md, prototypes.
- **Claude Code (Pro plan):** wrote the code under my review. I approved each plan before work started.
- **Runtime services in the product:** Groq-hosted language models (parsing and decisions), Deepgram nova-2 (speech-to-text), all-MiniLM-L6-v2 via ONNX (topic search), ffmpeg (rendering).

## What I decided (by me, not the AI)
- The problem statement and all 37 design decisions.
- Test-first for every feature; the AI wrote tests before code and I checked each red-then-green run.
- Speech model: nova-2 over nova-3 (nova-3 returned 0 filler words where nova-2 returned 18 on my recordings).
- Ask before cutting when a request is ambiguous; the AI turns vague requests into options, it does not guess.
- Undo, redo and restore are pure functions; "later speed wins" when edits overlap.
- Music stays on when restoring; edits never change the original file.
- Output must be the same for the same input (checked across 3 runs).

## Log
| Date | Tool | What the AI did | What I decided | Check |
|---|---|---|---|---|
| 17 Oct | Claude (chat) | Research, design docs, CLAUDE.md | Design decisions, problem statement | Prototypes run; 22/22 time-expression tests pass |
| 17 Oct | Claude Code | Core data model, undo/redo/restore, edit replay (cut, speed, reorder, captions), in reviewed steps | Approved each plan and its rules | 131 tests at that stage; ruff and mypy --strict clean |
| 17–18 Oct | Claude Code | Time mapping; storage layer (S3-compatible, SeaweedFS) | Rejected a first storage plan; tests must fail, not skip, when storage is down | 206 tests; make test exits non-zero with storage stopped |
| 18 Oct | Claude Code | Probe, normalise, ffmpeg render graph, captions, beep/mute, generated music, sync check, render job | Approved plans; rounding and caption timing rules | Deliberate breaks in each module turned tests red; 1050 tests |
| 18 Oct | Claude Code | Speech-to-text adapter and sentence segmentation | nova-2 default; our code owns sentence boundaries | 412 tests; sentence report on 6 captures |
| 18–19 Oct | Claude Code | HTTP API, upload and URL intake (SSRF guard), sessions, instructions, render, error registry, idempotency keys, auth, rate limit, signed callbacks, /ready, OpenAPI contract | Approved designs; asked for SSRF checks, which found a bypass that was fixed | 1512 tests in the container; 19 deliberate breaks turned tests red |
| 19 Oct | Claude Code | Compose setup verified from a clean checkout; audit of integration points I1–I10 against the form's wording | Form wording is the acceptance test; kept I3 and I9 Partial | Clean-checkout run; 13 deliberate breaks |
| 19 Oct | Claude Code | Runner that runs sessions into one output folder; determinism check | Chose the test sessions; a failed run is never reported as deterministic | 3 runs, identical timeline hashes |
| 19–20 Oct | Claude Code | Bleep, reorder, music, meaning search, filler and pause removal, ambiguity handling, speed and restore, two-speaker roles, data warnings | Rules for asking before cutting, the 0.27 search threshold (from measured scores), forward-only pause protection | Tests first for each part; live session files pass with repeatable hashes |
| 20 Oct | Claude Code | Hard-case sessions H1–H7; prompt fixes for misread live parses, each with a recorded-parse test | Prompt-only fixes; expected results written by hand, never edited to match output | hard_01, 02, 05 pass live; others pending (daily model quota) |
| 20 Oct | Claude Code | Switch model provider by configuration only | No vendor hard-coded | 2034 tests pass in the container; lint clean |
| 20 Oct | Claude Code | REPORT.md from the brief and the form (approaches, status per must-have, level and hard case, measured numbers recomputed from the results files, cost per unit, what does not work); on-screen notes for each demo-video segment | Asked for a report built from the brief and the form, and for what to show on screen in each demo segment | Statuses match testpack/index.md; render accuracy read from 51 sync blocks; code line numbers and server hard_06 output checked |

| 2026-10-20 | Claude Code | Test isolation: an autouse fixture in tests/conftest.py removes LLM_MODEL/LLM_FALLBACK_MODEL, so `make test` (run in the api container, which gets .env) no longer fails test_a_key_picks_groq_with_the_configured_models when .env picks 20b while 120b's daily quota is spent | I ran make test before recording the demo and pasted the one failure; the test's assertion is unchanged | reproduced on the host with LLM_MODEL/LLM_FALLBACK_MODEL=openai/gpt-oss-20b (1 failed), then 60 passed in test_parser_llm.py and 1928 passed, 1 skipped in tests/unit with the same variables set; ruff clean; .env never read
2026-10-20 | Claude Code | Live server switched to gpt-oss-120b with 20b as fallback (server .env edited in place, never committed), rebuilt at 9388861 with auto-captions, server parse cache truncated and reset to the laptop's 33 rows (dropping 10 parses made on the server that day, 6 of them 20b hard-case readings); deploy/README.md and REPORT.md now say prod runs 120b and what happens when its daily quota is spent | I chose to switch now without building the daily-429 fallback first, accepting PROVIDER_UNAVAILABLE after the quota, and chose the cache reset to the laptop rows | worker reports groq openai/gpt-oss-120b / fallback openai/gpt-oss-20b; all containers healthy; cache 43 -> 33; no jobs were running at the restart
2026-10-20 | Claude Code (separate session) | Demo page: GET /ui (static index.html calling the public /api/v1 routes; token typed into a password field and kept in sessionStorage for the tab only; "/" redirects to /ui; both routes hidden from the OpenAPI schema), tests/unit/test_ui.py (the page's instruction chips match the session files), Dockerfile copies sessions/ so that test runs inside the container, docs/demo-script-ui.md | decisions made in that session; a later session reviewed the files and committed them on my instruction | test_ui + OpenAPI contract + architecture 40 passed; unit suite 1962 passed, 1 skipped; ruff check + format clean on 183 files; no token or key in the files
