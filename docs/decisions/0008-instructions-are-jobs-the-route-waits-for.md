# 0008. Every instruction is a job; the route waits a measured 1.8 seconds

Status: accepted
Date: 2026-10-19

## Context
The form's I3 says anything slower than two seconds runs as a job. An instruction calls a language
model (`GroqParser.parse`: a blocking HTTPS call, 30 s per attempt, one backoff on HTTP 429, one retry
on the fallback model), so it can take far longer than two seconds, and until now it ran inline.
Guessing which instructions will be slow (from the cache, say) cannot be right: the model's latency
is not known in advance.

## Decision
`POST /sessions/{id}/instructions` makes a `Job(kind="instruction")` for every instruction, with no
exceptions, queues `instruction_job` (`app/jobs/instructions.py`), then looks at the job every 50 ms
for up to `INSTRUCTION_WAIT_S` (default 1.8, under the form's two seconds). If the job ended: 200
with the full answer, exactly the body and `Location` header as before. If it failed: the error
envelope with the registry's status. If it did not end: 202 with `job_id` and `Location`, and the
client polls `GET /jobs/{job_id}` like for any job; the answer is the job's `result`.

- The worker runs `run_instruction`, which calls the unchanged `apply_instruction`; `engine/` is
  untouched. A rejected answer (including a model outage the engine reports) is a succeeded job; only
  an unexpected exception fails it (`INSTRUCTION_INTERNAL_ERROR`, or `INSTRUCTION_TIMEOUT` when the
  queue stops it).
- The answer is kept in a new table `job_results`: `jobs` cannot gain a column on an existing
  database (ADR-0003), but `create_all` creates a new table. `JobView.result` carries it, so it also
  reaches signed callbacks.
- A typed `render` instruction starts its render inside the job, because after a 202 there is no
  request left to do it. The result carries `render_job_id` on either path.
- The route class already makes a POST idempotent, so a retry with the same key replays the 200 answer
  or the 202 and its job id, and the instruction is applied once.

## Alternatives considered
- Keep it inline: simple, but it is the one route that can take minutes and holds the session row
  locked meanwhile.
- Always answer 202: simplest to reason about, but every client must poll even for a cache hit.
- Decide from a cache lookup: a guess; a cache hit is fast, a miss is not necessarily slow.
- Server-sent events or long polling: more machinery than a 1.8 s wait and a poll.

## Consequences
Measured on 2026-10-19 (AMD Ryzen 7 7735HS, Docker on WSL2, real worker, Redis, Postgres and the real
language model): six model-backed instructions all took longer than 1.8 s (1.93 to 2.51 s in all), so
all six were 202; repeats served from the parse cache and rule-only instructions were 200 in 0.82 to
1.09 s. So with this model most instructions are 202, and a client must handle both.

About 0.7 s of each job was the work-horse re-importing the application, because RQ forks a fresh
process per job. The worker now preloads the job modules (`rq worker -c app.worker_settings`), which
cut the fast path from 0.82-1.09 s to 0.17-0.33 s and turned most model-backed instructions into 200s
(7 of 8 in a later run). The price is process isolation: the modules are shared by every job for as long
as the worker lives, so nothing process-wide (an engine, a connection) may be built at import time; a
test holds that. The route also takes an optional `callback_url`, registered and delivered by the same
code as every other job's (signed, retried, SSRF-checked). Two instructions for one session in quick succession are applied under the row lock but
not guaranteed in the order sent if more than one worker runs; the compose stack has one. If starting
a typed render fails after the instruction was applied, the job fails with the edit kept (as the old
route did).
