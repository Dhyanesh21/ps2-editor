# IncuBrix PS2: prompt-based video editing engine

## What it does

You upload a talking-head video (MP4 or MOV) and edit it by typing: "add a caption 'Welcome!' when I say welcome
to the channel", "cut the first 30 seconds", "remove the part about pricing", "undo". Every instruction gets
exactly one of three answers:

- **applied**: the operations performed and a before/after summary (new length, what moved);
- **needs_clarification**: a question with options ("I found 6 parts about 'pricing'. Which one do you mean?"),
  so nothing destructive is ever guessed;
- **rejected**: the reason, as an error code (impossible, out of range, or in conflict with an earlier edit).

The main rule is that **edits belong to words, not to clock positions.** A caption stores the IDs of its first and
last word, and every edit is an EditGroup in a history over the untouched original. The timeline is computed again
by replaying that history, so captions, mutes and bleeps stay on their words through cuts, speed changes, reorders,
undo, redo and restore. The same session always gives the same timeline hash. A language model only turns words
into a structured Intent; resolving, validating and applying it is ordinary deterministic code in `app/engine/`.
Rendering is a separate job that produces the video, captions (burned in, plus SRT/VTT) and a manifest.

Operations: cut, keep only, reorder, speed up or slow down (0.25x-4x), mute, bleep, captions (text overlays) and
their style, auto-captioning the whole video (word-anchored chunks of each sentence, ADR-0016), filler-word
removal, silence shortening (to 250 ms, with protected pauses), generated background music ducked under speech,
undo, redo, and restoring one earlier edit. **Not built yet:** uploaded music, and music on only part of the video. Times are **current edited time**
unless the user says "original" (ADR-0009), and every answer states its `time_policy`.

Live demo: `https://13.236.157.35.sslip.io` (`/docs` for the API, token in the Submission Form). The report,
with measured numbers and what does not work, is [REPORT.md](REPORT.md).

## Architecture

```mermaid
flowchart LR
  client["Client or session runner"] -->|"HTTPS, Bearer token,<br/>Idempotency-Key"| api["api (FastAPI)<br/>/api/v1, /health, /ready"]
  api --> pg[("Postgres<br/>videos, transcripts, sessions,<br/>jobs, idempotency keys")]
  api -->|"queue a job"| redis[("Redis 7.2<br/>RQ queue, rate limit")]
  redis --> worker["worker (RQ)<br/>intake, instruction, render,<br/>callback jobs"]
  worker --> pg
  api --> s3[("S3 storage<br/>SeaweedFS locally, AWS S3 in production")]
  worker --> s3
  worker -->|adapter| stt["Speech to text<br/>Deepgram nova-2 or mock"]
  worker -->|adapter| llm["Language model<br/>Groq, any OpenAI-compatible, or mock"]
  worker --> ff["ffmpeg / ffprobe"]
```

What happens to one instruction (`app/jobs/instructions.py` → `app/engine/apply.py`):

```mermaid
flowchart LR
  text["typed instruction"] --> router{"app/parser/router.py<br/>rules, no model"}
  router -->|"undo, redo, roles"| intent["Intent"]
  router -->|"anything else"| parser["app/parser/llm.py<br/>language model, cached"] --> intent
  subgraph engine ["app/engine/ (pure: no network, disk, clock or randomness)"]
    resolver["resolver.py<br/>words, times, topics<br/>→ word IDs, original ms"] --> validator["validator.py<br/>limits, conflicts,<br/>whole-video cuts"]
    validator --> history["history.py<br/>EditGroups, toggled,<br/>never deleted"]
    history --> replay["replay.py + timemap.py<br/>exact Fraction frames"]
  end
  intent --> resolver
  resolver -.->|ambiguous| q["needs_clarification"]
  validator -.->|impossible| rej["rejected + code"]
  replay --> tl["Timeline + sha256 hash"] --> ans["applied + templated summary"]
  tl --> render["render job (app/jobs/render.py)<br/>one ffmpeg graph, sync check, manifest"]
```

Intake (`app/jobs/intake.py`): the original is stored once under its sha256 and never rewritten; it is probed, given
a constant-frame-rate working copy if its frame rate is variable, transcribed word by word (start, end, speaker,
confidence), split into sentences, embedded for meaning search (MiniLM on onnxruntime), and scanned for data warnings
(low confidence, overlapping speech, possible speaker-label swaps). Design records: `docs/decisions/` (ADR-0001 to
0015). Timeline format: `schemas/timeline.schema.json`.

| Folder | What is in it |
|---|---|
| `app/engine/` | Pure editing logic: models, history, resolver, validator, replay, time map, hashing |
| `app/parser/` | Time phrases, the rule router, the language-model parser and its cache |
| `app/decider/` | Yes/no and scoring decisions behind an adapter (model or mock) |
| `app/media/` | Probe, normalise, speech to text, sentences, embeddings, data warnings, render, captions, audio effects, music, sync check |
| `app/jobs/` | Intake, instruction, render and callback jobs; sessions; URL fetch |
| `app/api/` | Routes, auth, rate limit, idempotency, error registry, logs with correlation ids, readiness, OpenAPI |
| `app/storage/` | S3 object store (write-once originals) and an in-memory fake |
| `runner/` | The session runner and the determinism check |
| `sessions/` | Scripted sessions (YAML) |
| `tests/` | `unit/`, `integration/` (real Postgres, Redis, SeaweedFS), `media/` (real ffmpeg), `live/` (real providers, off by default) |
| `testpack/` | Evidence: live results, determinism logs, `index.md` (each claim linked to a file) |
| `deploy/` | The EC2 deploy guide and `docker-compose.prod.yml` notes |

## Quick start

Setup, from nothing to a tested stack (Docker with Compose 2.24+ and git):

```
git clone https://github.com/Dhyanesh21/incubrix-ps2-editor.git
cd incubrix-ps2-editor
docker compose up -d        # api, worker, postgres, redis and seaweedfs (S3-compatible storage);
                            # no .env needed: .env.example is the baseline
curl localhost:8000/ready   # 200 once the database, Redis and storage all answer
make test                   # every test (unit, integration, end to end) in the container; no API keys
cp .env.example .env        # only to change a setting or add a key; .env overrides the example
                            # (`make up` does the copy for you when there is no .env)
make up                     # rebuild and restart after changing .env or the code
make openapi                # rewrite openapi.yaml after changing a route
```

Every `/api/v1` request needs `Authorization: Bearer <API_TOKEN>` (the value in `.env`, else the
placeholder in `.env.example`, which is public: set your own in `.env` for anything but a local
try-out; an empty token refuses everyone). `/health` and `/ready` are open. `make test` blanks the provider keys, so
it never calls a paid service, and it fails (instead of skipping) when storage or ffmpeg is missing.

Without keys, the mock adapters replay saved transcripts and parses, so only the saved instructions work. To edit
your own videos, put `DEEPGRAM_API_KEY` and `GROQ_API_KEY` (or another provider, below) in `.env` and run `make up`.
API docs for the running stack: `http://localhost:8000/docs`. Deploying to a server: `deploy/README.md`.

## Running the tests

| Command | What it runs |
|---|---|
| `make test` | Every test in the api container with the provider keys blanked: unit, integration (real Postgres, Redis and SeaweedFS; a missing service fails, never skips), media (real ffmpeg) and end-to-end (upload, intake, edit, render, download through the HTTP API) |
| `pytest` | The same suite on the host (needs ffmpeg; the integration tests skip without the stack) |
| `pytest tests/unit/test_worked_example.py` | One file; add `-k name` for one test |
| `make lint` | `ruff check`, `ruff format --check` and `mypy --strict` on `app/engine/` |
| `LIVE=1 pytest tests/live` | Real-provider checks; skipped unless `LIVE=1` and `GROQ_API_KEY` are set. They spend the provider's quota |

`make test` runs in the container, which holds a copy of the code from build time: run `make up` after a change.
CI (`.github/workflows/ci.yml`) runs lint and pytest on every push.

## API

| Route | What it does |
|---|---|
| `POST /api/v1/videos` | Upload a file (multipart) or give `{"url": ...}`. 202 with an intake `job_id` |
| `GET /api/v1/jobs/{job_id}` | Status (`queued`, `running`, `succeeded`, `failed`), progress 0-100, result and download links |
| `POST /api/v1/sessions` | Start an editing session on a ready video |
| `POST /api/v1/sessions/{session_id}/instructions` | One instruction (or the answer to a question). 200 with the answer, or 202 and a job (see "Instructions are jobs") |
| `GET /api/v1/sessions/{session_id}/timeline` | The current timeline, replayed from the history |
| `GET /api/v1/sessions/{session_id}/history` | Every EditGroup and whether it is on |
| `POST /api/v1/sessions/{session_id}/render` | Render the current timeline. 202 with a render `job_id` |
| `GET /health`, `GET /ready` | Liveness; readiness of the database, Redis and storage |

The contract is `openapi.yaml` (OpenAPI 3.1); `tests/unit/test_openapi_contract.py` fails if it drifts from the code.
Every POST takes an `Idempotency-Key` and an optional `X-Correlation-Id`; logs are JSON lines with both.

## Settings

Every setting is an environment variable. `.env.example` lists them all with their defaults and is the baseline;
`.env` (git-ignored) overrides it. `tests/unit/test_settings_from_env.py` fails if the code reads a setting that is
not listed there, or the example lists one the code never reads. Product rules the brief fixes (speed limits 0.25x-4x,
silences shortened to 250 ms, the 0.7 s caption minimum) are constants in code, not settings.

| Setting | Default | What it does |
|---|---|---|
| **Database and queue** | | |
| POSTGRES_USER, POSTGRES_PASSWORD, POSTGRES_DB | incubrix, a dev placeholder, incubrix | The Postgres container's user, password and database |
| DATABASE_URL | postgresql://...@postgres:5432/incubrix | Where the api and worker find Postgres |
| REDIS_URL | redis://redis:6379/0 | The RQ queue and the rate-limit counters |
| **Storage** | | |
| S3_ENDPOINT_URL | http://seaweedfs:8333 | S3 address; empty = real AWS S3 |
| S3_ACCESS_KEY, S3_SECRET_KEY | dev placeholders | S3 keys; empty = boto3's own credentials (an EC2 instance role) |
| S3_BUCKET | incubrix | Bucket for originals, transcripts and renders (created at startup if missing) |
| S3_PUBLIC_ENDPOINT_URL | http://localhost:8333 | Address used in download links for clients outside Docker; empty = S3_ENDPOINT_URL |
| RESULT_LINK_EXPIRES_S | 3600 | How long a signed download link works |
| AWS_DEFAULT_REGION | not set | Production only: the bucket's region, so links are signed for it (`deploy/README.md`) |
| **API** | | |
| API_PORT | 8000 | Port the api publishes |
| API_TOKEN | dev-token-change-me | Bearer token for every /api/v1 request; empty = nobody gets in. Set your own |
| RATE_LIMIT_REQUESTS, RATE_LIMIT_WINDOW_S | 120, 60 | Requests allowed per caller per window (seconds) |
| MAX_UPLOAD_BYTES | 536870912 (512 MiB) | Largest upload |
| MAX_JSON_BYTES | 1048576 (1 MiB) | Largest body of any other POST |
| MAX_INSTRUCTION_CHARS | 2000 | Longest instruction |
| INSTRUCTION_WAIT_S | 1.8 | How long POST .../instructions waits for its job before answering 202 |
| INSTRUCTION_JOB_TIMEOUT_S | 300 | RQ stops an instruction job after this |
| IDEMPOTENCY_TTL_S, IDEMPOTENCY_LOCK_S | 86400, 300 | How long a finished request replays its answer; how long an unfinished one blocks a duplicate |
| READY_TIMEOUT_S | 3.0 | Time each /ready check may take |
| UPLOAD_SPOOL_DIR | /tmp/incubrix-uploads (compose: /uploads) | Where an upload waits for its intake job (ADR-0010) |
| SITE_ADDRESS | not set | Production only: the HTTPS site name Caddy serves (`docker-compose.prod.yml`) |
| **Callbacks** | | |
| CALLBACK_HMAC_KEY | dev placeholder | HMAC-SHA256 key for X-IncuBrix-Signature; empty = callbacks off |
| CALLBACK_MAX_ATTEMPTS, CALLBACK_BACKOFF_S, CALLBACK_TIMEOUT_S | 4, 2.0, 10 | Delivery attempts, first wait (doubles each time), timeout per attempt |
| **Files in by URL** | | |
| URL_MAX_BYTES, URL_TIMEOUT_S, URL_MAX_REDIRECTS | 512 MiB, 60, 3 | Largest download, timeout and redirects for a video given by URL |
| **Logs** | | |
| LOG_LEVEL | INFO | JSON log level |
| **Language model** (ADR-0015) | | |
| LLM_PROVIDER | empty | groq, openai_compat or mock; empty = mock without a key |
| LLM_BASE_URL | empty | Chat-completions URL; empty = Groq's |
| LLM_API_KEY, GROQ_API_KEY | empty | The provider's key (LLM_API_KEY falls back to GROQ_API_KEY) |
| LLM_MODEL, LLM_FALLBACK_MODEL | empty (= openai/gpt-oss-120b, openai/gpt-oss-20b) | Main model; model tried once when the main one returns unusable output |
| LLM_LICENCE | empty | The provider's terms, written into every manifest |
| LLM_USD_PER_MTOK | gpt-oss-120b 0.15/0.60, 20b 0.075/0.30 | USD per million input/output tokens, for the manifest's cost estimate only |
| LLM_TIMEOUT_S, LLM_BACKOFF_S | 30, 1.0 | Timeout per call; the one wait after an HTTP 429 |
| LLM_MOCK_DIR | tests/fixtures/parses | Saved parses the mock replays |
| **Speech to text** | | |
| STT_PROVIDER | empty | deepgram or mock; empty = deepgram with a key, else mock |
| STT_MODEL | nova-2 | Deepgram model (ADR-0002 before changing) |
| STT_BASE_URL | empty | Where the audio is sent; empty = Deepgram's own address |
| DEEPGRAM_API_KEY | empty | Deepgram key |
| DEEPGRAM_MIP_OPT_OUT | true | Tell Deepgram not to keep the audio for training |
| STT_MOCK_FIXTURE | tests/fixtures/deepgram_sample.json | Transcript the mock returns |
| STT_TIMEOUT_S | 600 | Timeout of one transcription call |
| STT_USD_PER_MINUTE | 0.0043 | USD per audio minute, for the manifest's cost estimate only |
| **Media and jobs** | | |
| SILENCE_NOISE_DB, SILENCE_MIN_MS | -30, 300 | Silence detection at intake |
| MEDIA_TOOL_TIMEOUT_S | 600 | Longest one ffmpeg/ffprobe run |
| INTAKE_JOB_TIMEOUT_S, RENDER_JOB_TIMEOUT_S | 3600, 3600 | RQ stops an intake or render job after this |
| **Topic search** (ADR-0011) | | |
| EMBEDDER | empty | onnx or mock; empty = onnx when the model file is in EMBED_MODEL_DIR |
| EMBED_MODEL_DIR | /models/all-MiniLM-L6-v2 | The ONNX model (baked into the image) |
| **Sentences** | | |
| SENTENCE_MAX_WORDS, SENTENCE_MAX_MS, SENTENCE_MIN_WORDS | 40, 15000, 3 | Bounds for splitting the transcript into sentences |
| **Transcript data warnings** (ADR-0014) | | |
| LOW_CONFIDENCE_THRESHOLD | 0.5 | Words under this confidence are flagged LOW_CONFIDENCE_WORD |
| LABEL_SWAP_MAX_WORDS, LABEL_SWAP_MAX_GAP_MS | 2, 250 | How short a run of one speaker inside another's sentence counts as a possible label swap |

## Using another language-model provider

The provider is chosen in `.env` alone, then `make up` (ADR-0015). Any service with the OpenAI
chat-completions API and strict JSON-schema output (`response_format: json_schema, strict: true`) works:

```
LLM_PROVIDER=openai_compat                                   # groq (default with a key), openai_compat or mock
LLM_BASE_URL=https://api.example.com/v1/chat/completions     # empty = Groq's URL, for groq
LLM_API_KEY=...                                              # empty = GROQ_API_KEY
LLM_MODEL=the-provider-model-id                              # and LLM_FALLBACK_MODEL
LLM_LICENCE=the provider's terms and the model's licence     # shown in every render manifest
LLM_USD_PER_MTOK=the-provider-model-id=0.10/0.40             # cost estimate only
```

The parser and the decider always use the same provider. With no key at all the mock is used (`make test`
blanks every key). Strict-schema support differs between providers: before relying on a new one, send it the
recorded instructions once (`prototypes/record_parses.py`, which writes to a scratch folder by default). A
provider with a different API (for example Anthropic or Gemini native) needs one more `ChatClient` class in
`app/parser/llm.py`; nothing else changes. The parse cache key is the instruction and its context only, so
after switching provider, flush `llm_parse_cache` if the old provider's parses must not be replayed.

Speech to text is chosen the same way: `STT_PROVIDER` (`deepgram` or `mock`, empty = deepgram with a
`DEEPGRAM_API_KEY`, else the mock) and `STT_BASE_URL` (empty = Deepgram's own address, for example a
regional or self-hosted Deepgram endpoint). Another speech-to-text vendor has its own API, so it needs
one more `SttProvider` class in `app/media/stt.py`.

## Session runner (batch mode)

```
python -m runner sessions/worked_example.yaml --base-url http://localhost:8000   # one session
python -m runner sessions/ --base-url http://localhost:8000                      # every .yaml in a folder
```

A session file is a video and a list of steps, run in order against the API:

```yaml
name: worked_example                 # also the result folder's name
video: ../samples/me_1speaker.mp4    # relative to this file
steps:
  - instruction: "Remove the part about pricing"
    answer: "the second one"         # sent only if the step asks a question
    expect: {status: applied, length: "3:11.333"}   # length: the timeline, to within 1 frame
  - render: {preset: podcast}
    expect: {status: succeeded, sync: true}         # the manifest's sync check, against the timeline
```

`expect` also takes `code` (a rejection's code) and `summary_contains`. Every result of a run goes to
one folder, `results/<run_id>/` (or `--out`): `<session>/results.json` and `timeline.json` per
session, and one `summary.json`. Each POST carries an `Idempotency-Key` (`<run_id>:<session>:<step>:<kind>`,
so a retry inside a run is safe and a new run does the work again) and an `X-Correlation-Id`
(`<run_id>:<session>:<step>`) for finding the run in the logs. A 200 is the answer; a 202 is polled at
`GET /api/v1/jobs/{id}`. A busy language model (`PROVIDER_UNAVAILABLE`) is waited out (`--busy-wait-s`,
default 30) and sent again. The runner's own failures (`RUNNER_TIMEOUT`, `RUNNER_UNREACHABLE`,
`RUNNER_HTTP_ERROR`, `RUNNER_VIDEO_UNREADABLE`, `RUNNER_BAD_SESSION_FILE`,
`RUNNER_MANIFEST_UNREADABLE`, `RUNNER_UNEXPECTED_STATUS`) appear only in its results, never from the
API, so they are not in the table below.

`scripts/determinism.sh sessions/ --base-url http://localhost:8000` runs every session 3 times (`RUNS=`)
into one folder and exits non-zero if any step's `timeline_hash` differs between runs, or a run fails.
It prints how each reply arrived (200 or 202) per run: the hash must not depend on it.

## Error codes

Codes are UPPER_SNAKE_CASE. Add every new code to this table.

| Code | Raised by | Meaning |
|---|---|---|
| `NOTHING_TO_UNDO` | `history.undo` | There is no recorded action left to undo: nothing was done yet, or every action is already undone. |
| `NOTHING_TO_REDO` | `history.redo` | There is no undone action to re-apply: nothing was undone yet, or a new edit or toggle cleared the redo stack. |
| `UNKNOWN_GROUP` | `history.toggle_off`, `toggle_on`, `restore` | The given `group_id` is not in the history. |
| `GROUP_STATE_UNCHANGED` | `history.toggle_off`, `toggle_on`, `restore` | The group is already in the requested state (already off, or already on), so nothing would change and no undo step is recorded. |
| `UNKNOWN_WORD` | `replay.replay` | A reorder or caption operation names a word id that is not in the transcript. |
| `REORDER_INTO_SELF` | `resolver.resolve_intent`, `replay.replay` | A reorder asks to place a block after a word that lies inside that same block ("move 'our pricing is simple' after 'pricing'"). Nothing was changed. |
| `UNRESOLVED_RELATIVE_SIZE` | `replay.replay` | A caption or style op still has a relative size (`bigger`/`smaller`). The resolver must turn it into `s`, `m`, `l` or `xl` first. |
| `STYLE_TARGET_MISSING` | `replay.replay` (a timeline warning, not an exception) | A style op names a caption that is not in this timeline, usually because its caption's group is switched off. The style is skipped. |
| `OUT_OF_RANGE` | `timemap.output_to_source`, `resolver.resolve_intent` | The time is negative or at/after the end of the video it is measured on (the edited video, or the original when the instruction says so), or a range ends past that end, so nothing plays there. Nothing was changed. |
| `SUB_FRAME_SEGMENT_DROPPED` | `replay.replay` (a timeline warning, not an exception) | A piece of the original is shorter than one frame (on the source, or after speed on the output), so it was left out of the timeline and the words in it count as cut. The resolver snaps cut edges to frames, so this should not happen for edits it makes. |
| `STORAGE_NOT_FOUND` | `ObjectStore.get_bytes`, `ensure_bucket` | The object (or bucket) does not exist. `exists` turns this into `False` instead of raising. |
| `STORAGE_UNAVAILABLE` | `ObjectStore` methods | The store could not be reached (connection refused, timeout, DNS) or failed in some other unexpected way. Storage-dependent API routes answer 503 with this code. |
| `STORAGE_ACCESS_DENIED` | `ObjectStore` methods, `ensure_bucket` | The store refused our credentials or permissions (401/403). A missing bucket is only created on a real 404, never on this. |
| `NO_AUDIO_TRACK` | `normalise.normalise`, `extract_wav` | The video has no audio stream, so there is nothing to transcribe. Not retryable: the same file will always fail, the user must upload a video with sound. |
| `UNREADABLE_MEDIA` | `probe.probe`, `stt.DeepgramSTT.transcribe` | ffprobe cannot read the file as a video (not a media file, no video stream, no usable frame rate or duration). Not retryable. |
| `MEDIA_TOOL_FAILED` | `probe.probe`, `normalise.*` | ffmpeg or ffprobe is missing, timed out, crashed, or lacks the `libx264` or `aac` encoder. Retryable: an operator can fix the install and the same upload then works. |
| `VFR_NORMALISED` | `normalise.normalise` (a result warning, not an exception) | The file had a variable frame rate, so a constant-frame-rate working copy was made. The original is untouched. |
| `AUDIO_OFFSET_ALIGNED` | `normalise.normalise` (a result warning, not an exception) | The audio started a frame or more away from the first video frame, so the WAV was padded or trimmed to put every audio time on the video clock. |
| `STT_PROVIDER_UNAVAILABLE` | `stt.DeepgramSTT.transcribe` | The speech-to-text service could not be reached, timed out, or answered 408, 429 or 5xx. Retryable: the same audio can be sent again later. |
| `STT_AUTH_FAILED` | `stt.DeepgramSTT`, `stt.get_stt` | No Deepgram API key is configured, or the service rejected it (401 or 403). Not retryable until the key is fixed. |
| `STT_BAD_RESPONSE` | `stt.map_deepgram`, `stt.MockSTT`, `stt.DeepgramSTT.transcribe` | The service answered in a form we cannot use: not JSON, a missing or wrong-typed field, words out of order, or another 4xx such as 400 or 413. Not retryable. |
| `NO_SPEECH_DETECTED` | `stt.map_deepgram` | The speech-to-text answer contains no words. Not retryable: the audio has no speech. |
| `INTAKE_TIMEOUT` | `intake.run_intake` | The intake job ran longer than `INTAKE_JOB_TIMEOUT_S` (default 3600 s) and RQ stopped it. Retryable: the video stays pending, so sending the same file again tries again. |
| `INTAKE_INTERNAL_ERROR` | `intake.run_intake` | Something unexpected broke while processing an upload. The details stay in the worker log, not in the job. Not retryable: report it. |
| `NOTHING_TO_TARGET` | `resolver.resolve_intent`, `resolve_edit_ref`, `resolve_music_ref` | The instruction names nothing we can act on: no time found in the phrase (or more than one), a quote that is never said, a topic with no match, no caption, edit or music to point at, a place to move a part to that is said more than once, a part shorter than one frame, or a vague target such as 'the boring part'. Nothing was changed; give a time or a quote. |
| `UNSUPPORTED` | `resolver.resolve_intent`, `render.run_render` | A kind of edit or target we do not handle yet (auto captions on only part of the video, filler or silence removal in only part of the video, a pause length of 0.25 s or less, host/guest speakers, a speed with no factor, a caption with no text, uploaded music, music on only part of the video); also, in a render, music that has no seed to generate it from. Nothing was changed. |
| `SPEED_OUT_OF_LIMITS` | `resolver.resolve_intent`, `validator.validate_intent`, `validate_ops` | The speed is zero or negative, or outside 0.25x-4x: an absolute factor is checked on the Intent, and a relative one ("3x faster") on the final speed it would give. Nothing was changed. |
| `WORDS_NOT_IN_EDIT` | `resolver.resolve_intent` | The words or topic were said, but only in parts already cut from the current edit, so there is nothing left to point at. Restore that edit first. |
| `PARSE_FAILED` | `llm.GroqParser`, `llm.MockParser` | The language model did not return a usable reading of the instruction: not JSON, or JSON that breaks the Intent schema, twice in a row (one retry on the fallback model). Nothing was changed. Rephrase and try again. The mock raises it for an instruction it has no saved parse for. |
| `PROVIDER_UNAVAILABLE` | `llm.OpenAICompatClient`, `llm.get_parser`, `decider.get_decider` | The language model service could not be reached, timed out, rejected the API key, is missing its key, or answered 429 again after the one short wait, or 5xx. A 400 (the provider refusing the request itself) is `LLM_REQUEST_REJECTED`, not this. Retryable later; nothing was changed. It normally arrives as a rejected answer (HTTP 200, or a succeeded instruction job: `status: rejected`, this code, no `retryable` field); the 503 envelope is only for an instruction job that fails with it. |
| `LLM_REQUEST_REJECTED` | `llm.OpenAICompatClient` (parser and decider) | The provider answered HTTP 400: it refused OUR request as invalid. That can be a strict schema it does not accept (`duplicate_primitive_types`, live 2026-10-20), a prompt that is too long, or any other bad field, so the message makes no guess: it gives the provider's machine fields (type, code, schema_code, param, schema_path; Groq sends all of them) and logs its own text. It is not retryable, because it is a problem to fix on our side and not an outage, so neither the fallback model nor the runner sends it again. A 400 `json_validate_failed` (the model's answer broke the schema) is still retried once and then `PARSE_FAILED`. Nothing was changed. |
| `NOT_AN_EDIT` | `validator.validate_intent` | The message is not an editing instruction (a question, a chat). The reason the parser gave is in the message. Nothing was changed. |
| `WOULD_REMOVE_EVERYTHING` | `validator.validate_ops` | The cuts (this part plus other parts of the same instruction, on top of earlier edits) would leave less than one frame of video. Nothing was changed; keep some of it. |
| `CONFLICTS_WITH_EDIT` | `validator.validate_ops`, `clarify.check_repeat` | Two parts of one instruction change the same part of the original in ways that cannot both be true (a cut and a speed-up, or two different speeds), or the same instruction was just applied to the exact same part of the original, so doing it again would change nothing; or an undo or restore that says "but keep the music" would switch off the edit that added the music. Nothing was changed. |
| `ALREADY_AUTO_CAPTIONED` | `resolver.resolve_intent` | "Auto-caption the video" was asked while an earlier auto-caption edit is still on. A second set would repeat every line, so nothing was changed; undo or switch off that edit first (ADR-0016). |
| `ANSWER_NOT_UNDERSTOOD` | `clarify.reask` | The user's answer to a question matched no option (label, ordinal, time or decider), even after asking once more. The question is dropped and nothing was changed; say the instruction again. |
| `CANCELLED` | `apply.apply_instruction`, `resolver.resolve_intent` | The user answered "no" to a yes/no question (for example "Cut it too?"), or answered "Neither" when a vague request ("the boring part", "make it shorter") was offered pauses or um/uh to remove instead, so nothing was changed. |
| `CAPTION_HIDDEN` | `apply.apply_instruction` (an answer warning, not an exception) | A caption was showing and an edit cut all of its words, so it is hidden (not deleted; undo brings it back). The answer says "Caption 'Welcome!' removed: its words were cut." |
| `TIME_BASIS_SHARED` | `apply.apply_instruction` (an answer warning, not an exception) | The instruction said "original" and gave two or more times. One basis applies per instruction (ADR-0009), so every time in it was read as original time; the edit is applied and the answer says "'original' applies to all 2 times in this instruction." Say the times in two instructions to mix bases. |
| `FILLER_NEXT_TO_BLEEP` | `apply.apply_instruction` (an answer warning, not an exception) | A filler word's frames overlap or share an edge with a bleeped word, so cutting it would clip or butt up against what the bleep hides. It is kept, and the answer says "Kept 'Uh' at 1:49: it touches a bleeped word." Undo the bleep first to remove it. |
| `FILLER_TOO_SHORT` | `apply.apply_instruction` (an answer warning, not an exception) | A filler word is shorter than one frame, so there is nothing a cut could take. It is kept, and the answer says so. |
| `PAUSE_PROTECTED` | `apply.apply_instruction` (an answer warning, not an exception) | Silence shortening found a pause longer than asked, but an earlier "keep the pause after ..." protects it, so it was left whole. The answer says "Kept the 5.26 s pause after 'use': it is protected." |
| `PAUSE_ALREADY_SHORTENED` | `apply.apply_instruction` (an answer warning, not an exception) | A pause was protected after an earlier edit had already shortened it. Protection only applies from now on and never un-cuts (ADR-0012), so the pause stays at 250 ms; the answer names that edit: restore it to get the full pause back, then shorten again and the protected pause is kept. |
| `WORD_TIMING_CLAMPED` | `stt.map_deepgram` (a transcript warning, not an exception) | A word's end ran into the next word (seen on nova-3), so its end was trimmed to the next word's start. The words and their text are unchanged. |
| `LOW_CONFIDENCE_WORD` | `data_warnings.scan` (a transcript warning, not an exception) | The speech-to-text gave a word a confidence under `LOW_CONFIDENCE_THRESHOLD` (default 0.5). Every one is listed in `data_warnings` when the session starts. An edit that touches the word is still applied, and its answer repeats the warning ("'Thank' at 18:26.47 (original time): the transcript is unsure of this word (confidence 0.49, under 0.50)."). The word is never changed. |
| `OVERLAPPING_SPEECH` | `data_warnings.scan` (a transcript warning, not an exception) | Two speakers' words overlapped in the provider's answer, so two people may be talking at once. Words that only touch don't count. The stored words are trimmed as for `WORD_TIMING_CLAMPED`, and the overlap is kept beside them. An edit over it can clip either speaker. |
| `POSSIBLE_LABEL_SWAP` | `data_warnings.scan` (a transcript warning, not an exception) | A short run of one speaker's words (at most `LABEL_SWAP_MAX_WORDS`, default 2) sits inside another speaker's sentence: no sentence end and at most `LABEL_SWAP_MAX_GAP_MS` (default 250) between them and that speaker's turn. This is a heuristic, so the labels may be wrong. It is listed when the session starts, when a role names one of the two speakers, and when an edit touches those words. The labels are never changed. |
| `CAPTION_COLOR_UNKNOWN` | `captions.to_ass` (a warning, not an exception) | A caption asks for a color that is not a known name or `#RRGGBB`, so the preset's color is used instead. The caption is still burned in. |
| `RENDER_SYNC_FAILED` | `sync_check.check`, `render.run_render` | The finished render is more than 1 frame off the timeline it was made from: its video or audio length differs by more than 1 frame, or its audio starts more than 1 frame from the picture. Nothing is published; the job fails. Not retryable: the same render fails the same way. |
| `RENDER_TIMEOUT` | `render.run_render` | The render job ran longer than `RENDER_JOB_TIMEOUT_S` (default 3600 s) and RQ stopped it. Retryable. |
| `RENDER_INTERNAL_ERROR` | `render.run_render` | Something unexpected broke while rendering. The details stay in the worker log, not in the job. Not retryable: report it. |
| `INSTRUCTION_TIMEOUT` | `instructions.run_instruction_job` | The queue stopped an instruction job (`INSTRUCTION_JOB_TIMEOUT_S`), for example a language model that never answered. Nothing was changed. Retryable. |
| `INSTRUCTION_INTERNAL_ERROR` | `instructions.run_instruction_job` | Something unexpected broke while working out an instruction. The details stay in the worker log, not in the job. Not retryable: report it. |
| `RIGHTS_NOT_DECLARED` | `render.build_manifest` (a manifest warning, not an exception) | The render request gave no source-video licence or consent, so `manifest.json` records them as undeclared. The render still completes. |
| `NOT_FOUND` | `jobs.sessions`, API job route | The job, session or video named in the request does not exist. `details` says which. |
| `METHOD_NOT_ALLOWED` | the framework, via `errors.install_handlers` | The path exists but not for that HTTP method. The `Allow` header lists the methods that work. Not retryable. |
| `VIDEO_NOT_READY` | `jobs.sessions.create_session` | The video is still being processed (or was processed by an older version that did not keep its probe facts: upload it again). Not retryable as is; poll the intake job, then try again. |
| `VALIDATION_FAILED` | API routes | The request body is missing, malformed, empty, or asks for both a file and a URL. `details.errors` lists what is wrong. |
| `URL_NOT_ALLOWED` | `fetch.check_url`, `fetch.download`, `callbacks.deliver` | The URL is not http/https, has a user name or password, or points (directly, by name or by redirect) at a non-public address. This covers `callback_url` too. Not retryable. |
| `URL_FETCH_FAILED` | `fetch.download` | The URL could not be downloaded: name not found, connection failed, an HTTP error, too many redirects, an interrupted or empty body. Retryable when the cause was the network or a 408/425/429/5xx. |
| `PAYLOAD_TOO_LARGE` | `fetch.download`, API upload, body-size middleware | The file is larger than `MAX_UPLOAD_BYTES` (upload) or `URL_MAX_BYTES` (URL), or another POST body is larger than `MAX_JSON_BYTES`. Not retryable. |
| `TIMELINE_SOURCE_MISMATCH` | `render.submit_render` | A render was asked for with a timeline made from a different original than the video it names. Not retryable: the API never builds such a request itself, so this means a caller bug. |
| `IDEMPOTENCY_KEY_REUSED` | `idempotency.IdempotentRoute` | The `Idempotency-Key` was already used for a different request (another path, query or body). Use a new key for a new request. Not retryable. |
| `IDEMPOTENCY_IN_PROGRESS` | `idempotency.IdempotentRoute` | A request with the same `Idempotency-Key` and the same content is still running. Retryable: send it again shortly and the finished answer is replayed. |
| `NOT_READY` | `ready.ready` | `GET /ready` found the database, Redis or storage not answering (or too slow). `details.checks` names each as `ok`, `failed` or `timeout`; the reason is in the server log, never in the response. Retryable. |
| `UNAUTHORIZED` | `auth.authenticate` | The `Authorization: Bearer <token>` header is missing, malformed or wrong, or the server has no `API_TOKEN` set (it then refuses everyone). The answer is the same in every case. Not retryable until the token is fixed. |
| `RATE_LIMITED` | `ratelimit.check` | The caller sent more than `RATE_LIMIT_REQUESTS` requests in the current `RATE_LIMIT_WINDOW_S` window. `Retry-After` (and `details.retry_after_s`) say how many seconds to wait. Retryable. |
| `INTERNAL_ERROR` | `correlation.CorrelationMiddleware` | Something unexpected broke while serving a request. `details.correlation_id` is the `X-Correlation-Id` to quote: the cause is in the server log under that id, never in the response. Not retryable as is. A failed job whose stored code is missing or unknown also shows this. |

The history functions raise these as `HistoryError`, replay raises `ReplayError`, timemap raises `TimeMapError`, the object store raises `StorageError` and the media code raises `MediaError` (which also carries `.retryable`) and the language code raises `LanguageError` (also carries `.message`); all carry the code in `.code`. Every error leaves the API as `{"error": {"code", "message", "retryable", "details"}}`; a failed job shows the same four fields in its `error`. The status, the `retryable` flag and the message of each code come from one table in `app/api/errors.py`, and `tests/unit/test_error_registry.py` checks that table against this one and against every code raised in `app/`.

## Instructions are jobs

`POST /api/v1/sessions/{id}/instructions` queues a job and waits up to `INSTRUCTION_WAIT_S` (1.8 s)
for it. Done in time: `200` with the answer. Not done: `202` with a `job_id` and a `Location`, and the
answer is the `result` of `GET /api/v1/jobs/{job_id}` once its status is `succeeded`. A client must
handle both. The body may also carry a `callback_url`, signed like every other job's callback. See
ADR-0008.

## Callbacks

`POST /api/v1/videos` and `POST /api/v1/sessions/{id}/render` accept an optional `callback_url`
(http or https, a public address). When the job ends, the service POSTs the same JSON that
`GET /api/v1/jobs/{job_id}` returns, with `X-IncuBrix-Signature: sha256=<hex>`: HMAC-SHA256 of the
raw body under `CALLBACK_HMAC_KEY`. Check it over the bytes you received, with a constant-time
compare. Delivery is best effort: 5xx, 408, 425, 429 and network errors are retried up to
`CALLBACK_MAX_ATTEMPTS` times with a doubling wait; a redirect or any other 4xx is not. After the
last try the callback is dropped, and it never changes the job. A receiver can see one callback
twice, so dedupe on `job_id`; if none arrives, `GET` the job. See ADR-0007.
