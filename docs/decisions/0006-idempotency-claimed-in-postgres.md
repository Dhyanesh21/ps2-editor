# 0006. Idempotency keys are claimed in Postgres by primary key

Status: accepted
Date: 2026-10-18

## Context
Every POST may carry an `Idempotency-Key` (I4). A retried request must give the first answer and
must not queue a second job, even when the retry reaches a different API process while the first
request is still running. The typed `render` instruction must also queue one render, not two.

## Decision
Table `idempotency_keys` (`app/api/idempotency.py`, `app/db.py`): primary key `(scope, key)`, a
hash of the request, a state (`in_progress` or `done`) and the stored answer. A route class on the
v1 router claims the key with an INSERT before the route runs; the primary key lets only one
INSERT win. Then:

- same key, same request, finished: the stored answer again (header `Idempotent-Replayed: true`)
- same key, same request, still running: 409 `IDEMPOTENCY_IN_PROGRESS`, retryable
- same key, another request: 422 `IDEMPOTENCY_KEY_REUSED`
- the route fails: the claim is released, so the caller can fix the request and send it again

Only a 2xx answer is kept. A claim that never finished stops blocking after `IDEMPOTENCY_LOCK_S`; a
finished record stops replaying after `IDEMPOTENCY_TTL_S`. A request is its method, path with
query, and body; a multipart body is compared by its parts (a file by the hash of its content),
because clients pick a new boundary on every attempt. `scope` is empty now and becomes the caller
once token auth exists. It is a column from the start because `create_all` (ADR-0003) cannot add
one later.

## Alternatives considered
- Redis `SET NX`: fast, but the claim and the answer would live apart from the rows the job
  created, and a flush would silently turn replays into duplicate work.
- A middleware around the whole app: it sees bytes, not the parsed route, and would buffer every
  upload to hash it.
- Storing error answers too: a transient failure would then be replayed for a day.

## Consequences
Two extra writes per keyed POST. A keyed upload is hashed while its parts are parsed (the file is
hashed from the spooled copy, not held a second time). Two requests that differ only in JSON key
order count as different requests. Expired rows are removed when the next keyed request arrives,
so the table needs no separate cleanup job.
