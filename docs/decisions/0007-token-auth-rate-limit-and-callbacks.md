# 0007. One bearer token, a fixed-window limit in Redis, callbacks as their own job

Status: accepted
Date: 2026-10-18

## Context
Piece 3 of Phase 5 (I3) needs three things on the v1 API: callers must be identified, a caller must
not be able to flood the service, and a caller who gave a URL must be told when a job ends, in a way
they can check. Each has a cheap answer and a more complete one; this records which we took.

## Decision
**Auth.** One shared token, `API_TOKEN`, sent as `Authorization: Bearer <token>`. It is checked in the
v1 route class (`app/api/auth.py`), before the rate limit and before the idempotency layer reads a
body or claims a key. With no token configured nobody gets in (closed by default), and a missing,
malformed or wrong token all give the same 401 `UNAUTHORIZED`. Both sides are hashed with SHA-256 and
compared with `hmac.compare_digest`: the inputs are then the same length, and the comparison takes the
same time wherever they differ. The caller is `caller_id(token)`, a short hash that is stored as the
idempotency scope and in rate-limit keys, so the token itself is never stored or logged.

**Rate limit.** A fixed window per caller in Redis (`app/api/ratelimit.py`): `INCR` a key that names
the caller and the window, `EXPIRE` it when it is created. Over the limit: 429 `RATE_LIMITED` with
`Retry-After`. If Redis cannot be reached the check is skipped and a warning is logged, because the
limit is a protection and losing it for a while is better than refusing every request.

**Callbacks.** `callback_url` on `POST /videos` and `POST /sessions/{id}/render` is checked with the
URL-fetch guard and stored in `job_callbacks` in the same commit as the job. Delivery
(`app/jobs/callbacks.py`) is its own RQ job, queued by name with `depends_on` the main job and
`allow_failure`, so it runs when the main job is over whatever the result. It POSTs the same JSON as
`GET /jobs/{id}`, signed with HMAC-SHA256 over the raw body (`X-IncuBrix-Signature: sha256=<hex>`),
retries 5xx, 408, 425, 429 and network errors with a doubling wait, and does not follow redirects.
The URL is checked again at delivery and the connection goes to the address that passed.

## Alternatives considered
- Per-user API keys in a table: the right next step when there is more than one customer, but it
  needs key management and hashing at rest, and nothing in the brief asks for it. `caller_id` is the
  seam: a table lookup can replace the comparison without touching idempotency or the limiter.
- Token bucket or sliding window: smoother, but needs a Lua script or a sorted set. The fixed window
  allows up to twice the limit across a boundary, which does not matter for this API.
- Sending the callback from the end of the job function: one fewer queue entry, but it holds an
  intake or a render open while a slow receiver times out, and `render` and `intake` would have to
  import the code that sends it (a cycle, since sending reuses the URL guard in `fetch`).
- A timestamp inside the signed payload (replay protection): the brief asks for a signature over the
  body. Receivers dedupe on `job_id`, since a job has one callback and a retry can repeat it.

## Consequences
Delivery is best effort, not guaranteed. Up to `CALLBACK_MAX_ATTEMPTS` tries are made, so a receiver
can get the same callback twice (it processed the first but our read of its answer timed out): it
should dedupe on `job_id`. A worker killed mid-delivery, or a receiver down for longer than the
retries, means no callback, and `job_callbacks.state` says `failed`. A failed delivery never changes
the job: its status, error and links stay exactly as they were. The caller can always
`GET /jobs/{id}`. A callback body carries presigned download links, which expire after
`RESULT_LINK_EXPIRES_S`. Rotating `API_TOKEN` changes every caller id, so idempotency keys saved
under the old one stop matching; they expire after `IDEMPOTENCY_TTL_S` anyway.
