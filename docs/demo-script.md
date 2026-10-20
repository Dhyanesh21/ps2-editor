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

**On screen:** the browser, full screen, on `https://13.236.157.35.sslip.io/health` showing `{"status":"ok"}`, so the
live URL is in the address bar from the first second. Terminals A-C are already open behind it, each at the repo
folder with an empty prompt. Nothing else is visible: no `.env`, no token file, no email or chat windows.
> Hi, I'm Dhyanesh. This is my prompt-based video editing engine for IncuBrix Assessment 2. You type an
> instruction, a language model turns it into a structured intent, and my own deterministic code resolves it,
> validates it and applies it to a timeline. The original video is never changed. It's running live on AWS at
> 13.236.157.35.sslip.io. In this video: the tests, one clean run of the brief's worked example, one failure, and
> one design decision in code.

### 0:25-0:50 Start the tests (Terminal A) - Integration 1

**On screen:** Terminal A, maximised. Type the command (don't paste it), so the viewer sees `make test`. Stay on it
until pytest's first progress dots appear: that shows it really started in the container. Then switch away; it
keeps running.
```bash
make test
```
> One command runs every test: unit, integration and end-to-end. The provider keys are blanked, so everything uses
> the mock speech-to-text and mock language-model adapters, with no API keys. I'll come back when it finishes.

### 0:50-1:20 Start the clean run (Terminal B) - Integration 10, Must-have 8

**On screen:** Terminal B, maximised. Both lines typed, with the `--base-url https://13.236.157.35.sslip.io` part
readable. The `export` line shows `$(cat ~/.incubrix-prod-token)`, never the token itself; do not echo it. After
Enter the terminal stays silent: the runner prints only when the session ends. Say so, so a silent terminal does
not look stuck. Optional (5 s): `sessions/worked_example.yaml` in VS Code, showing the 8 `instruction:` lines and the
`answer: "the second one"` line.
```bash
export API_TOKEN="$(cat ~/.incubrix-prod-token)"
.venv/bin/python -m runner sessions/worked_example.yaml --base-url https://13.236.157.35.sslip.io
```
> This is my session runner, the batch tool from the brief. It plays the brief's 8-step worked example against the
> live server: it uploads my own test video, sends each instruction, answers the clarification question, renders,
> and checks every expected result. The token comes from a file, so it never appears on screen.

### 1:20-2:10 The live service (browser) - Integration 2, 3, 5, 8

**On screen**, the browser, one tab after another:
1. `/health` (about 5 s): `{"status":"ok"}`.
2. `/ready` (about 10 s): the database, Redis and storage checks, each `ok`. Point at the three names.
3. `/docs` (about 35 s): the Swagger page. Scroll slowly through the route list so every path shows `/api/v1/`.
   Expand `POST /api/v1/sessions/{session_id}/instructions` and stop on its responses: **200 and 202** (the job
   rule). Expand `GET /api/v1/jobs/{job_id}` and point at `status` and `progress` in the response schema. Expand
   one error response and point at `code`, `message`, `retryable`, `details`. Point at the `Idempotency-Key`
   header parameter on a POST.

Do NOT click **Authorize** or **Try it out**: the curl box prints the token.
- `/health`: "Liveness."
- `/ready`: "Readiness checks the database, Redis and S3 storage."
- `/docs`, scroll the routes:
> Every route is under /api/v1, and this matches openapi.yaml, which a contract test checks. Anything slow is a
> background job: the POST returns 202 with a job id, and GET jobs shows status, progress and result links. Every
> POST accepts an Idempotency-Key. Errors always use one JSON shape: code, message, retryable, details. The codes
> are listed in the README.

### 2:10-3:40 One design decision in code (VS Code) - Must-have 2, 4, 7

**On screen:** VS Code, maximised, with the side bar and the bottom panel closed so the code fills the screen. Zoom in
until about 25 lines fit. Select the lines you are talking about, so the viewer's eye follows the cursor:
- `models.py:182`: the `Anchor` class with its `first_word` / `last_word` fields, then scroll 6 lines to
  `Provenance` at line 188 (the "why").
- `replay.py:292`: the docstring "first alive word in, last alive word out", then the loop that builds `alive`, and
  the `status="hidden" if not alive else ... "partial"` line (hidden, not deleted).
- `timemap.py:59`: `source_to_output` and its `int` input and output (milliseconds, no floats); point at the
  `Fraction` maths below it.
- ADR-0009 (if time): the **Decision** paragraph only.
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

**On screen:** Terminal C, maximised; type the two lines as in Terminal B (token by `cat`, never shown). Optional (5 s):
`sessions/hard_06.yaml` in VS Code, so the viewer can read the three instructions and their `expect:` codes before the
results come back.
```bash
export API_TOKEN="$(cat ~/.incubrix-prod-token)"
.venv/bin/python -m runner sessions/hard_06.yaml --base-url https://13.236.157.35.sslip.io
```
> Now the brief's hard case six: "Speed up 10x", "cut everything", and a three-part instruction where one part is
> impossible.

### 4:00-4:30 Tests finished (Terminal A) - Integration 1

**On screen:** Terminal A, maximised. Scroll to the bottom so pytest's final summary line (`N passed` and the time) is
in the middle of the screen, and hold it for about 3 seconds. If anything failed or was skipped, leave it on screen
and say what it is: the video is unedited, and hiding a red line would be worse.
> All tests pass, about two thousand of them. No API keys were used.

Scroll so the final `passed` line is clearly visible.

### 4:30-5:40 The failure and how it is handled (Terminal C, then `results/<id>/hard_06/results.json`) - Must-have 3, Hard case 6

**On screen:**
1. Terminal C: the `FAIL hard_06 hash ...` line with its failed step, and the `results:` folder line under it.
   Hold it while you say "FAIL".
2. VS Code: open `results/<id>/hard_06/results.json` (copy the folder from the `results:` line) and fold it to the
   `steps` array. For each step, point at `instruction`, then in `replies[-1].answer` at `status` and `code`:
   - step 1: `rejected`, `SPEED_OUT_OF_LIMITS`
   - step 2: `rejected`, `WOULD_REMOVE_EVERYTHING`
   - step 3: `rejected`, with three entries in `parts`. The first two have no `code` (they would have worked); the
     third has `NOTHING_TO_TARGET` (on the server's 20b model). Then `ops: []` (nothing applied), and the failed
     `checks` entry, which shows the expected and the actual code side by side.
   - step 4: `NOTHING_TO_UNDO`, which proves step 3 left nothing behind.
3. Point at `timeline_hash`: it is the same on every step, so nothing changed.
> Step 1: 10x is rejected with SPEED_OUT_OF_LIMITS, because my limit is 0.25 to 4x. Step 2: "cut everything" is
> rejected, WOULD_REMOVE_EVERYTHING. Step 3 is marked FAIL, and I want to show it honestly. The expected code was
> SPEED_OUT_OF_LIMITS, but the model on the server, gpt-oss-20b, left "speed up 10x" without a target, so my
> resolver says NOTHING_TO_TARGET. What matters is how the system handled it: multi-part instructions are all or
> nothing, so nothing was applied, and the answer names exactly which part failed. Step 4, undo, correctly says
> there is nothing to undo. The video was never touched. This is documented in the deploy guide, and it's why the
> parser and the resolver are separate.

### 5:40-7:10 The clean run result (Terminal B, then `results/<id>/worked_example/results.json`) - Core worked example, Must-have 1, 3, 4, 5, 6, 7

**On screen:**
1. Terminal B (about 5 s): `PASS worked_example hash ...` and the `results:` line.
2. VS Code, `results/<id>/worked_example/results.json`, folded to `steps`. For each step open `replies[-1].answer`
   and select the `summary` line; the numbers to expect are from the 2026-10-19 run:
   - 1: "Added caption 'Welcome!' at 0:41 (current time)." Say 0:41: the brief says 0:42, but on this clip the words
     start at 0:41.
   - 2: "Cut 0:00-0:30 (current time). New length 3:12."
   - 3: expand `replies[0]`: `needs_clarification`, the `question`, and its `options`. On this clip it lists **6**
     pricing sentences, not the brief's three, because the clip says "pricing" six times. Then `replies[1]`:
     `applied`, "Cut 1:27-1:29".
   - 4: "Sped up 1:00-1:30 to 2x (current time)", and the `time_policy: "current_output"` field.
   - 5: "Restored: Cut the first 30 seconds."; 6: "Undid: ..."; 7: "Changed the style of caption 'Welcome!'."
3. The render step: `sync` (`av_offset_frames: 0.0`, `length_diff_frames` under 1, `ok: true`), then `links`.
4. Browser: open `links.output` and seek to about 0:12. Pause on the red "Welcome!" over "welcome to the channel",
   with the player's time visible. The link has a signature in its query string: zoom the page so the address bar
   is not the focus, and do not copy the link anywhere.
5. Browser: open `links.manifest` and scroll to `models` (provider, model, version), `cost_estimate.total_usd` and
   `sync`.
6. Back in `results.json`: the step hashes and `final_timeline_hash`. Put the same hash from
   `testpack/phase6/determinism/determinism_live.log` (3 runs, `SAME`) next to it if there is time.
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

**On screen:** `REPORT.md` in VS Code (Markdown preview), scrolled to "6. What does not work, and why", so the limits
you name are visible as you say them. End on that screen; stop the recording only after you finish speaking.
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
