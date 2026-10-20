# Demo video script, UI version (target 7:30, limit 8:00, one unedited take)

The brief wants four things in the video:
- one clean run
- one failure and how the system handles it
- the tests running
- one design decision explained in code

This version does the clean run and the failure in the demo page (`/ui`) on the local stack. The terminal does the two
things the page cannot: `make test` and the batch runner. The older terminal-only script is `docs/demo-script.md`.

| Where | What it proves | Form rows |
|---|---|---|
| Terminal A | `make test`, no API keys | 4_Integration 1 |
| Terminal B | batch runner writes `results/<run_id>/` | 4_Integration 10, 2_Must_haves 8 |
| UI | worked example, 3-way answers, time policy, undo/restore, render | 3_Levels Core, 2_Must_haves 1, 3, 5, 6, 7 |
| UI | hard case 6, the error codes, all-or-nothing parts | 2_Must_haves 3, 6_Hard_cases 6 |
| UI (network) | 202 + job polling, Idempotency-Key, error envelope, health/ready | 4_Integration 3, 4, 5, 8 |
| VS Code | content anchoring in code | 2_Must_haves 2, 4, 7 |

## Before recording (about 20 minutes, mostly waiting)

1. Stack up and current: `docker compose up -d --build`, then `curl -s localhost:8000/ready` says `ready`.
2. **Warm the parse cache: one rehearsal, up to 9 Groq parses, once.**
   - `worked_example` needs 6 parses (steps 1, 2, 3, 4, 5, 7). "the second one" and "undo" are matched by our own
     code.
   - `hard_06` needs 3 parses (steps 1-3).
   - After this run, the same steps on the same video cost 0, from the UI too: the cache key is the instruction text
     plus the timeline it was said on.
   ```bash
   .venv/bin/python -m runner sessions/worked_example.yaml --base-url http://localhost:8000
   .venv/bin/python -m runner sessions/hard_06.yaml --base-url http://localhost:8000
   ```
   - Note how long the render takes. It also proves the video `v_9d14d4a045afe32b` is in the local database.
   - Note the `final_timeline_hash`. The live server's is `b198ea1b98a5...`; claim "same as live" on camera only if
     they match.
3. Browser (zoom 110-125%):
   - Tab 1: `http://localhost:8000/ui`. Paste the token into the top-right box. It shows as dots and is kept for that
     tab only.
   - Tab 2: `http://localhost:8000/docs`, as a backup only. Never click Authorize.
4. Rehearse the UI part once in a spare session. The clicks cost 0 parses now. Then reload Tab 1 so the thread is
   empty. The token stays.
5. Terminals, at the repo folder, large font, empty prompts. Do **not** type the token; the runner reads `.env`
   itself.
   - A: for `make test`
   - B: for the runner
6. VS Code tabs:
   - `app/engine/models.py:182` (`Anchor`)
   - `app/engine/replay.py:292` (`_place_captions`)
   - `app/engine/timemap.py:59` (`source_to_output`)
   - `REPORT.md`
7. No secrets on screen: `.env` closed everywhere, and no email or chat windows. Recorder on the whole screen, Do Not
   Disturb on.

## Script

### 0:00-0:20 Intro (UI, Tab 1)
**On screen:** the empty page, with the status dots green: health, database, redis, storage.
> Hi, I'm Dhyanesh. This is my prompt-based video editing engine for IncuBrix Assessment 2. You type an instruction, a
> language model turns it into a structured intent, and my own deterministic code resolves, validates and applies it.
> The original video is never changed. This page is a thin client: it only calls the public /api/v1 routes. The dots
> are /health and /ready: database, Redis and storage.

### 0:20-0:40 Start the tests (Terminal A) - Integration 1
Type it, and wait until the first pytest dots appear:
```bash
make test
```
> One command runs every test, unit, integration and end-to-end, with the provider keys blanked, so it uses mock
> speech-to-text and mock LLM adapters. About three minutes; I'll come back to it.

### 0:40-1:00 Start the batch runner (Terminal B) - Integration 10, Must-have 8
```bash
.venv/bin/python -m runner sessions/hard_06.yaml --base-url http://localhost:8000
```
> This is the session runner from the brief: it plays a YAML session against the API and writes every answer to one
> results folder. It's running hard case 6 in the background. I'll do the same case by hand in the UI later.

### 1:00-3:00 The clean run: the worked example (UI) - Core, Must-have 1, 3, 6, 7
1. In the Video card, paste `v_9d14d4a045afe32b` into "or an existing video_id" and click **New session**.
   > Same file, same id: an upload is stored once by its sha256.

   Point at the Timeline card: **3:42.800**, 6684 frames, the source sha256, "time policy current_output".
2. Click the chips one by one; each fills the box, and Enter sends it. Pause on every card: the green or amber pill,
   the summary, and the `time: current_output` badge.

| Chip | Card shows | Timeline card | Say |
|---|---|---|---|
| 1 | applied, "Added caption 'Welcome!' at 0:41" | 3:42.800, captions 'Welcome!' shown | "Attached to the 4 words. The brief says 0:42; on my clip the words start at 0:41." |
| 2 | applied, "Cut 0:00-0:30 ... New length 3:12" | 3:12.800 | "30 seconds shorter, and the caption moved with its words." |
| 3 | **amber**, needs_clarification, a question with 6 option buttons | unchanged | "Pricing is said six times on this clip, so it asks instead of guessing." |
| 4 ("the second one") | applied, "Cut 1:27-1:29" | 3:11.333 | "An ordinal answer, matched by my code, not the model." |
| 5 | applied, "Sped up 1:00-1:30 to 2x" | 2:56.333, segments "1 sped" | Point at `time: current_output`: "It states the time policy it used." |
| 6 | applied, "Restored: Cut the first 30 seconds." | 3:26.333 | "Restore switches that one edit off. The pricing cut and the speed change stay." |
| 7 (undo) | applied, "Undid: ..." | 2:56.333 | "Undo reverses only step 5." |
| 8 | applied, "Changed the style of caption 'Welcome!'" | unchanged | "'That caption' resolves to the only caption." |

3. Open the folded "operations, each with its why" on card 8 for 3 seconds: `anchor.first_word`, `why.instruction`,
   `why.time_policy`.
4. Click **Render** at about 2:50. The render bar starts.
   > Rendering is a separate background job: the POST returned 202 with a job id, and the page polls the job's status
   > and progress. Every POST sends an Idempotency-Key.

### 3:00-4:20 One design decision in code (VS Code) - Must-have 2, 4, 7
The render runs while you talk. Same text as `docs/demo-script.md` 2:10-3:40, shortened:
- `models.py:182` `Anchor`:
  > A caption doesn't store "0:42". It stores the ids of its first and last word. History holds word ids or
  > original-time milliseconds, never output time.
- `replay.py:292` `_place_captions`:
  > Output times are recomputed by replaying the history over the untouched original. A caption is placed from its
  > first alive word to its last; all words cut means hidden, not deleted, so a restore brings it back.
- `timemap.py:59` `source_to_output`:
  > Integer milliseconds in, exact fractions for frames and speed, no floats. That's why the same session always
  > gives the same timeline hash.

### 4:20-5:20 The failure (UI) - Must-have 3, Hard case 6
Click **New session** again (same video_id), then the Hard case 6 chips:

| Chip | Card shows | Say |
|---|---|---|
| 1 "Speed up 10x" | red, `SPEED_OUT_OF_LIMITS` | "My limit is 0.25 to 4x." |
| 2 "Cut everything" | red, `WOULD_REMOVE_EVERYTHING` | "It would leave nothing." |
| 3 three-part | red, the part list: parts 1-2 ok, part 3 failed with its code | "All or nothing: nothing applied, and it names exactly which part failed." |
| 4 undo | red, `NOTHING_TO_UNDO` | "Proof that step 3 left nothing behind." |

Point at the length: still **3:42.800**, and the hash is the same on all four cards.
> Rejections are answers, not crashes: a code, a message, and the timeline untouched.

### 5:20-5:50 Tests and runner finished (Terminals A and B) - Integration 1, 10
- A: scroll so the final `N passed` line is centred and hold it for 3 s. If anything failed, leave it on screen and
  say what it is.
- B: the `PASS` or `FAIL hard_06` line and the `results:` folder.
  > The runner checked the same four steps against expected codes, and wrote results.json into that folder.
- If B says FAIL, say why from its failed check, honestly: the model read part 3 differently, and nothing was
  applied either way.

### 5:50-7:00 The render (UI, Render card) - Must-have 5, Integration 7, 9
1. The bar at 100%, then the player. Seek to about **0:12** and pause on the red "Welcome!" over "welcome to the
   channel".
   > Caption on the right words, after a cut, a speed change, a restore and an undo.
2. Click **manifest.json** (new tab) and scroll to `models`, `cost_estimate`, `sync` (`ok: true`,
   `av_offset_frames`, `length_diff_frames`).
   > Audio and video in sync within one frame, and length equal to the timeline. The files are in S3-compatible
   > storage, served as signed download links.
3. If the render is not done by 5:50: do 7:00 first, say "it's a background job, here is its progress", then come
   back.

### 7:00-7:30 Wrap-up (VS Code, `REPORT.md` section 6)
> To sum up: a clean run of the worked example, a handled failure, the tests, and content anchoring in code. The
> report lists what does not work yet. Thanks for watching.

## If it goes off-script (keep recording)
- A red card says `PROVIDER_UNAVAILABLE`: read it out as a second handled failure ("the model was busy, nothing
  changed, retryable true") and click the chip again.
- A red `UNAUTHORIZED` card: the token box is empty. Paste it off-camera, or say "no token, no access" and carry on.

## After recording
Note the real timestamps for the form (Demo video URL in 1_Your_Details, then each row in the table at the top).
