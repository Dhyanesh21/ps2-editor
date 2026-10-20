# Demo video script (target 7:30, limit 8:00, one unedited take)

The brief asks for an unedited screen recording of at most 8 minutes with: one clean run, one failure and how the
system handles it, the tests running, and one design decision explained in code. The Submission Form accepts
"demo video MM:SS" as evidence, so each part below names the form rows it proves.

The slow parts (tests ~3 min, clean run ~5 min: upload and render) start in the first minute and run while you
talk. Both live sessions replay cached parses: 0 Groq tokens.

- Clean run: `sessions/worked_example.yaml` (the brief's 8-step example) on the live server.
- Failure: `sessions/hard_06.yaml` on the live server: two correct rejections and one honest FAIL with nothing applied.

## Before recording (about 10 minutes)

1. Rehearse once end to end (0 Groq). Note how long the render takes.
2. No secrets on screen: close `.env` in every editor, never `cat ~/.incubrix-prod-token`, and do not click
   Authorize on `/docs` (its curl box prints the token).
3. Windows, all at `~/project/incubrix-ps2-editor`, large font:
   - Terminal A: `make test` (the local stack must be up: `docker compose ps` healthy).
   - Terminal B: the clean run. Terminal C: the failure run.
   - VS Code tabs: `app/engine/models.py:182` (`Anchor`), `app/engine/replay.py:292` (`_place_captions`),
     `app/engine/timemap.py:59` (`source_to_output`), `docs/decisions/0009-time-policy.md`.
   - Browser tabs: `https://13.236.157.35.sslip.io/health`, `/ready`, `/docs`.
4. Recorder: OBS (Display Capture) or ShareX for the whole screen (Game Bar records one app only). Do Not Disturb on.
5. `curl -s https://13.236.157.35.sslip.io/ready` says ready.

## Script

### 0:00-0:25 Intro (README or /health on screen)
> Hi, I'm Dhyanesh. This is my prompt-based video editing engine for IncuBrix Assessment 2. You type an
> instruction, a language model turns it into a structured intent, and my own deterministic code resolves it,
> validates it and applies it to a timeline. The original video is never changed. It's running live on AWS at
> 13.236.157.35.sslip.io. In this video: the tests, one clean run of the brief's worked example, one failure, and
> one design decision in code.

### 0:25-0:50 Start the tests (Terminal A) - Integration 1
```bash
make test
```
> One command runs every test: unit, integration and end-to-end. The provider keys are blanked, so everything uses
> the mock speech-to-text and mock language-model adapters, with no API keys. I'll come back when it finishes.

### 0:50-1:20 Start the clean run (Terminal B) - Integration 10, Must-have 8
```bash
export API_TOKEN="$(cat ~/.incubrix-prod-token)"
.venv/bin/python -m runner sessions/worked_example.yaml --base-url https://13.236.157.35.sslip.io
```
> This is my session runner, the batch tool from the brief. It plays the brief's 8-step worked example against the
> live server: it uploads my own test video, sends each instruction, answers the clarification question, renders,
> and checks every expected result. The token comes from a file, so it never appears on screen.

### 1:20-2:10 The live service (browser) - Integration 2, 3, 5, 8
- `/health`: "Liveness."
- `/ready`: "Readiness checks the database, Redis and S3 storage."
- `/docs`, scroll the routes:
> Every route is under /api/v1, and this matches openapi.yaml, which a contract test checks. Anything slow is a
> background job: the POST returns 202 with a job id, and GET jobs shows status, progress and result links. Every
> POST accepts an Idempotency-Key. Errors always use one JSON shape: code, message, retryable, details. The codes
> are listed in the README.

### 2:10-3:40 One design decision in code (VS Code) - Must-have 2, 4, 7
1. `models.py`, `Anchor` (first_word / last_word) and `Provenance`:
> The most important rule in the brief is that edits belong to content, not to a clock position. So a caption
> doesn't store "0:42". It stores the IDs of its first and last word. Positions in the history are word IDs or
> milliseconds in original time, never output time. Every operation also carries a "why": the instruction, what it
> matched, and the time policy.
2. `replay.py`, `_place_captions`:
> Output times are always computed again by replaying the history over the untouched original. For each caption
> I take its words, keep the ones still alive after cuts, and place it from the first alive word to the last. If
> all its words are cut, it's hidden, not deleted, so restoring the cut brings it back. It also has a minimum
> display time for sped-up captions.
3. `timemap.py`, `source_to_output`:
> This maps an original moment to where it plays now, using exact fractions for frames and speeds, never floats.
> That's why the same session always gives the same timeline hash.
4. Optional (10 s), ADR 0009:
> User times mean current time unless they say "original", and every answer states which policy it used.

### 3:40-4:00 Start the failure run (Terminal C, after Terminal B's upload has finished)
```bash
export API_TOKEN="$(cat ~/.incubrix-prod-token)"
.venv/bin/python -m runner sessions/hard_06.yaml --base-url https://13.236.157.35.sslip.io
```
> Now the brief's hard case six: "Speed up 10x", "cut everything", and a three-part instruction where one part is
> impossible.

### 4:00-4:30 Tests finished (Terminal A) - Integration 1
> All tests pass, about two thousand of them. No API keys were used.

Scroll so the final `passed` line is clearly visible.

### 4:30-5:40 The failure and how it is handled (Terminal C, then `results/<id>/hard_06/results.json`) - Must-have 3, Hard case 6
> Step 1: 10x is rejected with SPEED_OUT_OF_LIMITS, because my limit is 0.25 to 4x. Step 2: "cut everything" is
> rejected, WOULD_REMOVE_EVERYTHING. Step 3 is marked FAIL, and I want to show it honestly. The expected code was
> SPEED_OUT_OF_LIMITS, but the model on the server, gpt-oss-20b, left "speed up 10x" without a target, so my
> resolver says NOTHING_TO_TARGET. What matters is how the system handled it: multi-part instructions are all or
> nothing, so nothing was applied, and the answer names exactly which part failed. Step 4, undo, correctly says
> there is nothing to undo. The video was never touched. This is documented in the deploy guide, and it's why the
> parser and the resolver are separate.

### 5:40-7:10 The clean run result (Terminal B, then `results/<id>/worked_example/results.json`) - Core worked example, Must-have 1, 3, 4, 5, 6, 7
- `PASS worked_example hash ...`: "All 8 steps pass."
- Step 1: applied, the caption is on the 4 words.
- Step 2: "The video is 30 seconds shorter and the caption moved with its words."
- Step 3: "The system asked: pricing comes up more than once, which one? The runner answered 'the second one', and
  then it applied."
- Step 4: point at `time_policy`: "It states it used current time."
- Steps 5 and 6: "'Put the intro back' restores that one edit, and undo reverses only step 5."
- Step 7: "'that caption' resolves to Welcome!, the only caption."
- Render step: open the `output` link and play near 0:12 (the red "Welcome!" on "welcome to the channel"). Open the
  `manifest`:
> The manifest lists the models and their versions, the cost estimate, and the sync check: audio and video within
> 1 frame, and the length matches the timeline.
- Hash:
> This timeline hash is identical every time this session runs. Only the AI's reading is non-deterministic, and
> that's cached and fed into deterministic code.

### 7:10-7:40 Wrap-up
> To sum up: one clean run of the worked example, one handled failure, the tests, and the content-anchoring
> design. The report covers what doesn't work yet: no fallback when the 120b model hits its daily limit, uploads
> held in memory up to 1 GB, and the two hard-case steps the 20b model reads differently. Thanks for watching.

## If it goes off-script (keep recording: the video is unedited)

- The render has not finished by 5:40: do the failure part first, say "the render is a background job, here's its
  progress", show a `GET /jobs` poll, then come back.
- A Groq error appears: that is a second handled failure. Read the answer out: "the provider was busy, so the
  answer is rejected with PROVIDER_UNAVAILABLE and nothing changed."

## After recording

1. Upload unlisted (YouTube, or Google Drive with "anyone with the link"). Put the link in 1_Your_Details, Demo video URL.
2. Write down the real timestamps and cite them in the form:

| Video moment | Form row |
|---|---|
| tests running and finished | 4_Integration 1 |
| /docs tour | 4_Integration 2, 3, 5, 8 |
| runner | 4_Integration 10, 2_Must_haves 8 |
| design decision | 2_Must_haves 2, 4, 7 |
| hard_06 | 2_Must_haves 3, 6_Hard_cases 6 |
| worked_example result | 3_Levels Core worked example, 2_Must_haves 1, 5, 6, 7 |
