# PS2 Requirement ID Map

Source: `docs/CLAUDE_CODE_PLAYBOOK.md` section I (and task-block commit tags for I1–I10/H1–H7 detail).
Every ID is one row of the IncuBrix Submission Form. `/evidence <ID>` records the proof for that row in `testpack/index.md`.

## M1–M8 — Sheet 2, Must-haves
| ID | Meaning |
|---|---|
| M1 | Never damage the original |
| M2 | Edits stick to content (captions, mutes, bleeps, effects follow the words/time, not a fixed clock) |
| M3 | Three-way answers (Applied / Needs clarification / Rejected) |
| M4 | Predictable — AI only translates words into Intents; your code decides everything else |
| M5 | Render matches the timeline within 1 frame |
| M6 | All operations, including undo/redo/restore |
| M7 | Clear time policy, stated in every answer |
| M8 | Integration Standard + runner + live demo |

## C1–C3 — Sheet 3, Core
| ID | Meaning |
|---|---|
| C1 | All must-haves pass |
| C2 | The 8-step worked example runs on your own video |
| C3 | One 1-speaker + one 2-speaker video both work |

## A1a–A1d — Advanced: "Edits that shift each other"
| ID | Meaning |
|---|---|
| A1a | Captions follow the words they're anchored to |
| A1b | All words of a caption cut → caption removed, and the user is told |
| A1c | Partial-cut rule (caption shows over the remaining words) |
| A1d | 0.7 s minimum caption display |

## A2a–A2c — Advanced: "Ambiguity and references"
| ID | Meaning |
|---|---|
| A2a | "that caption" / "the second one" resolved correctly |
| A2b | "the boring part", "make it shorter", "put back what I removed" — vague asks handled |
| A2c | Meaning search ("pricing" finds "cost") — matches shown before cutting |

## A3a–A3e — Advanced: "Conflicts"
| ID | Meaning |
|---|---|
| A3a | Repeated instructions are safe (no double-cut) |
| A3b | Protected pauses survive silence removal |
| A3c | Impossible / whole-video cuts rejected |
| A3d | Overlapping speed rule (later speed wins) |
| A3e | Multi-part instructions: all-or-nothing, reported per part |

## A4 — Advanced: "Two speakers"
| ID | Meaning |
|---|---|
| A4 | Guest's old-job example: removes only guest lines, asks about the host's lead-in |

## O1a–O4 — Outstanding (stretch)
| ID | Meaning |
|---|---|
| O1a | Cuts snap to the nearest silence |
| O1b | Low-confidence words flagged, not blindly edited |
| O1c | VFR video / no-audio handled cleanly |
| O1d | Warnings for overlapping speech and speaker-label swaps |
| O2 | 60-minute video, instruction latency under 3 s |
| O3 | OpenTimelineIO export |
| O4 | 40 scenarios running in CI |

## I1–I10 — Sheet 4, Integration Standard (the form's own words)
Checked against the Submission Form (sheet 4, "Integration Standard - 2 marks each (20)"). The status of each point and its evidence are in `docs/integration-audit.md`.

| ID | Point | What exactly we check |
|---|---|---|
| I1 | One-command start and test | docker compose up starts the service and everything it needs (database, storage, local test servers). One command runs all tests (unit, integration and at least one end-to-end) with no API keys. A .env.example lists every setting. |
| I2 | Documented HTTP API | An openapi.yaml (OpenAPI 3.1) that matches the running service exactly. All routes under /api/v1/. |
| I3 | Background jobs | Anything slower than 2 seconds runs as a job: POST returns 202 with a job_id; GET /api/v1/jobs/{job_id} returns status (queued, running, succeeded, failed), progress 0-100 and result links. Optional callback URL, signed with HMAC-SHA256 in an X-IncuBrix-Signature header. |
| I4 | Safe retries | An Idempotency-Key header on every POST: sending the same request twice with the same key returns the same job and never does the work twice. |
| I5 | Clear errors | Errors are JSON: {"error": {"code", "message", "retryable", "details"}}. Codes are UPPER_SNAKE_CASE and listed in the README. |
| I6 | Configuration | All settings, paths, model names and limits come from environment variables or a config file. No hard-coded paths or keys. |
| I7 | Files in, files out | Inputs accepted as an upload or a URL. Outputs saved to S3-compatible storage (MinIO in the compose file is fine) and returned as download links. |
| I8 | Logs and health | Structured JSON logs with timestamp, level, job_id and the X-Correlation-Id from the request. GET /health and GET /ready endpoints. |
| I9 | Output manifest | Every result includes a JSON manifest: which models/providers and versions were used, settings, seed, timings, cost estimate, warnings, and licence/rights information. |
| I10 | Batch runner | A command-line tool that runs a folder or file of test inputs against the API and writes all results to one folder. We use this to test every submission the same way. |

## H1–H7 — Sheet 6, Hard cases (`sessions/hard_0N.yaml`)
| ID | Case |
|---|---|
| H1 | Caption → cut its sentence → restore (caption returns) |
| H2 | Reorder → mute a word inside it; filler removal into a bleeped word |
| H3 | "Remove 0:30-0:40" twice; "caption at 5:00" on a short video; "80 seconds" / "a minute twenty" / "the last 10 seconds" |
| H4 | "Undo the second-to-last cut but keep the music"; "make it bigger" with no caption |
| H5 | "Remove everything after I say thanks" (thanks ×4) |
| H6 | "Speed up 10x"; "cut everything"; three-part instruction with one impossible part |
| H7 | Two speakers with label swap, overlap, background music, VFR phone video |

## Note
A level row in the form (e.g. the A3 row) counts as Yes only when **all** its sub-IDs are proven.
