# Report: IncuBrix PS2, prompt-based video editing engine

State as of 2026-10-20, commit `fe1210d`. Live demo: `https://13.236.157.35.sslip.io` (token in the Submission Form).
Every claim below names the file that proves it. The evidence ledger is `testpack/index.md`, the Integration
Standard audit is `docs/integration-audit.md`, and the design records are `docs/decisions/0001-0015`.
Sections are numbered so the Submission Form can point at them ("REPORT.md §4").

## 1. The problem as I read it

Applying one edit is easy. The hard part is a **conversation** of edits, where every cut, speed change or reorder
shifts the times that earlier and later edits depend on. So the design starts from one rule: **an edit belongs to
words, not to a clock position.** Everything else follows from that rule, and output times are always computed,
never stored.

## 2. Approaches considered and why I chose mine

| Question | Considered | Chosen | Why |
|---|---|---|---|
| How an edit remembers where it is | Store output times (`1:40`) and shift them after every edit; store original times only | **Word IDs (first/last word) or integer ms in original time** (`app/engine/models.py`, `Anchor`) | Output times go stale after the first cut. Word anchors survive cuts, speed changes, reorders and restores with no bookkeeping. |
| How the timeline is produced | Mutate one timeline in place; let the LLM write the timeline | **Replay**: the history of EditGroups is replayed over the untouched original every time (`app/engine/replay.py`) | Undo, redo and restore become switching a group on or off. Nothing is ever deleted, and the original can't be damaged (M1, M6). |
| What the language model may do | LLM produces operations with times; LLM produces the timeline | **LLM returns an Intent only** (`app/parser/`). Resolving targets, validating and applying is my own pure code in `app/engine/` | Keeps the result deterministic (M4) and testable without a model. The parse is cached, so a replayed session costs 0 tokens. |
| Frame and speed arithmetic | Floats, `round()` | **`Fraction` fps and num/den speeds, round half up once per segment edge** | Floats drift by a frame after a few edits, and `round()` rounds half to even. Exact maths makes the timeline hash reproducible (M4, M5). |
| Timeline identity | UUIDs, timestamps | **sha256 of canonical JSON** (sorted keys, no spaces, nothing random) | The same session gives the same hash on every run. That hash is the determinism test. |
| Time policy (M7) | Always original time; ask every time | **Current edited time unless the user says "original"; one basis per instruction; stated in every answer** (ADR-0009) | The user looks at the edited video. The worked example's step 4 only makes sense in current time. |
| Multi-part instructions | Apply the parts that work | **All or nothing; the answer lists every part as ok or failed** (ADR-0004) | One instruction is one undo step, so a half-applied instruction can't be undone cleanly. |
| Speech to text | Deepgram nova-3 (the playbook's choice); local faster-whisper | **Deepgram nova-2**, configurable (ADR-0002) | On my own clips nova-3 returned 0 of 18 filler words, had 4 overlapping word timings, and heard "pricing" as "raising". Filler removal and the worked example need both. |
| Meaning search ("pricing" finds "cost") | One LLM call per topic; sentence-transformers (adds torch, ~2 GB) | **MiniLM-L6-v2 on onnxruntime, sentences embedded once at intake** (ADR-0011) | Same vectors with no torch, and no LLM call, so no rate limit. Matches are shown before anything is cut. |
| Vague requests ("the boring part") | Let the model judge "boring" | **Rule-based options (long pauses / um-uh / neither), always asked** | "Never guess on anything destructive." A model's taste is not reproducible. |
| Slow work vs the 2-second rule (I3) | Guess which instructions are slow | **Every instruction is a job; the route waits 1.8 s, then answers 200 or 202** (ADR-0008) | The model's latency can't be known in advance. |
| Storage and queue | MinIO, Redis 7.4+ | **SeaweedFS locally, S3 in production, Redis 7.2, Postgres** (ADR-0001) | MinIO is AGPL and archived, and Redis 7.4+ is RSAL/SSPL/AGPL. The brief asks for commercially usable code with no AGPL. |
| LLM provider | Groq hard-wired | **Any OpenAI-compatible provider from `.env`** (ADR-0015) | Groq's free daily cap stopped live runs on 2026-10-20, and its paid tier could not be bought. |

## 3. Architecture in one paragraph

`POST /api/v1/videos` (upload or URL) → intake job: original stored once under its sha256 (never rewritten),
probe, VFR normalised to a working copy, Deepgram words, sentences, embeddings, data warnings →
`POST /sessions` → `POST /sessions/{id}/instructions` → a job runs `router` (rules, no LLM, for undo/redo/role
phrases) or the LLM parser → **Intent** → `resolver` (words, times, topics → word IDs / original ms, asks when
ambiguous) → `validator` (limits, whole-video cuts, conflicts) → one **EditGroup** in the history → `replay` →
Timeline (hash) → answer `applied | needs_clarification | rejected` with a templated summary and `time_policy`.
Render is a separate job: one ffmpeg filter graph per render, captions burned in (ASS) plus SRT/VTT, a sync check
against the timeline, outputs to S3 as signed links, and a `manifest.json`. `engine/` is pure: no network, disk,
clock or randomness, which `tests/unit/test_architecture.py` enforces.

## 4. What works

### 4.1 Must-haves

| # | Status | Evidence | Notes |
|---|---|---|---|
| M1 Never damage the original | Yes | `testpack/phase6/live_folder/`, `SOURCES.md` (sha256 column), `tests/integration/test_storage_seaweedfs.py` | Byte-identical after every live run; the storage interface has no delete. |
| M2 Edits stick to content | Partial | `tests/unit/test_replay.py`, `tests/unit/test_replay_effects.py`, `tests/media/test_effects_from_replay.py`, `testpack/phase6/live_folder/worked_example/` | Captions follow their words live. Mute and bleep are proven at the replay and render layers. The live sessions that close the ledger's gap (hard_01 caption→cut→restore, hard_02 reorder + mute inside + filler into a bleep) **passed on 2026-10-20** but are still in the git-ignored `results/hardcheck/`; they need copying into `testpack/` and a ledger row. |
| M3 Three-way answers | Yes | `testpack/phase6/live_folder/` (22 answers of all three kinds) | A question or a rejection leaves the timeline hash unchanged. |
| M4 Predictable | Yes | `testpack/phase6/determinism/determinism_live.log`, `tests/unit/test_determinism.py`, `tests/unit/test_architecture.py` | 3 sessions × 3 live runs with the real model and STT, identical hashes on every step. |
| M5 Render matches the timeline | Yes | render steps in `testpack/phase6/`, `testpack/phase7/`, `tests/media/test_render_sync.py` | See §5: A/V offset 0 frames, length within 1 frame, on every render. |
| M6 All operations, undo/redo/restore | Partial | `tests/unit/test_history.py`, `tests/unit/test_auto_captions.py`, `testpack/phase7/7_2_*`, `7_3_*`, `7_5_*` | Every listed operation is now built. Auto-captioning the whole video was added in `fe1210d` (ADR-0016): one caption per chunk of each sentence, in one undo step, following its words like any caption. It is proven by unit and render tests but **not yet run live**. The music + "undo the second-to-last cut but keep the music" session (hard_04) failed live before fix `9074f1e` and has not been re-run live since (§6). |
| M7 Clear time policy | Yes | ADR-0009, `testpack/phase6/live_folder/` | `time_policy` is in every answer; `TIME_BASIS_SHARED` warns when "original" covers several times. |
| M8 Integration Standard, runner, live demo | Partial | `docs/integration-audit.md` (18/20), `runner/`, `deploy/README.md` | The runner and the live demo work (cold start 26.5 s). I3 and I9 are Partial (§6). |

### 4.2 Levels

- **Core.** The worked example (C2) passes live on my own video: all 8 steps, render in sync
  (`testpack/phase6/live_folder/worked_example/`), and again on the AWS server. C3 passes on my 1-speaker recording
  and the 4-speaker AMI meeting. C1 ("all must-haves pass") is not claimed while M2, M6 and M8 are Partial.
- **Advanced.** Built and tested at least at engine level: captions follow words, hidden-not-deleted with a
  `CAPTION_HIDDEN` message, partial-cut rule, 0.7 s minimum (A1a-d). Live with sessions: "that caption" / "the
  second one" (A2a), vague asks with options (A2b), meaning search shown before cutting (A2c), repeated
  instructions ask before a second cut (A3a), protected pauses (A3b), later speed wins (A3d), and the guest's
  lines removed with the host's lead-in asked about (A4). A3c and A3e hold on the server (10x and "cut everything"
  rejected; a three-part instruction applies nothing and names the failing part), but with a different code than
  expected (§6).
- **Outstanding.** Not claimed. Done: cut edges snap to silence within 150 ms (O1a), low-confidence words
  flagged, never auto-edited (O1b). Partial: VFR is normalised and no-audio fails with `NO_AUDIO_TRACK` (O1c);
  overlap and label-swap warnings are proven on crafted transcripts only (O1d). Missing: O2, O3, O4 (§6).

### 4.3 Integration Standard: 18 / 20

I1, I2, I4, I5, I6, I7, I8, I10 Yes; I3, I9 Partial. Each clause is checked in `docs/integration-audit.md`, and
`tests/unit/test_integration_audit.py` checks that every file and test it names exists.

### 4.4 Hard cases (sheet 6)

Sessions are in `sessions/hard_01..07.yaml` and `hard_07_vfr.yaml`; runs are in `results/hardcheck/` (to be
copied into `testpack/`).

| Case | Latest result |
|---|---|
| H1 caption → cut its sentence → restore | **Pass** live (3 runs): the caption is hidden with a message, then comes back. |
| H2 reorder + mute inside; filler into a bleep | **Pass** live: the filler next to the bleep is kept and reported (`FILLER_NEXT_TO_BLEEP`). |
| H3 repeat cut, caption at 5:00, "80 seconds" | First run failed 3 steps; fixed in `8e20979` (bare durations are moments, range checked before text). On the server everything passes except "add a caption at 5:00": gpt-oss-20b reads it as `NOT_AN_EDIT` instead of the expected `OUT_OF_RANGE`. |
| H4 undo second-to-last but keep the music; "make it bigger" | First run failed 3 steps (parser misreadings); prompt fix `9074f1e` with recorded-parse tests. **Not re-run live** (Groq daily cap). |
| H5 "after I say thanks" ×4 | **Pass** live: it asks which "thanks". |
| H6 10x, cut everything, 3-part with one impossible part | Server: 10x and "cut everything" pass. In the 3-part instruction nothing is applied and the failing part is named, but 20b leaves "speed up 10x" without a target, so the code is `NOTHING_TO_TARGET`, not `SPEED_OUT_OF_LIMITS`. |
| H7 two speakers, swap, overlap, music, VFR phone video | Live reruns blocked by the Groq daily cap (`PROVIDER_UNAVAILABLE`). On the synthetic two-voice clip, nova-2 **dropped the overlapped lines**, so there was nothing to warn about; overlap and swap warnings are proven on crafted and AMI transcripts only. |

## 5. Measured numbers (sheet 5)

| Metric | Value | Conditions and evidence |
|---|---|---|
| Instruction latency | Warm 434-494 ms, cold first instruction 1,287 ms. **5-min and 60-min medians: not measured.** | AWS m7i-flex.large (2 vCPU, 8 GiB), 3:43 own clip, hard_06 session, cached parses, 2026-10-20 (`deploy/README.md` §4.5). In-process: create session median 31.6 ms, get timeline median 8.5 ms, 20 runs on a 2,453-word meeting (`docs/integration-audit.md`). |
| Render accuracy | Largest A/V offset **0 frames**; largest length difference **1 frame** (limit 1); every sync check `ok` | 51 renders read from the sync blocks in `testpack/` (14) and `results/` (37), local laptop and server. |
| Determinism | **100%** (3 of 3 sessions, every step) | worked_example, clip_c_short, ami_four_speakers × 3 live runs with real Groq and Deepgram, 2026-10-19 (`testpack/phase6/determinism/`). |
| Clarification quality | **8 of 8** ambiguous instructions asked; 0 guessed | Committed live session results in `testpack/phase7/` (pricing ×2, fillers, "put back what I removed", "thanks" ×4, "the boring part", "make it faster", guest's topic), plus worked-example step 3. |
| Word clipping | **Not measured** | The 20-cut listening check (`testpack/clipping_check.md`) has not been done. |
| Cost | See §6.1 | |

Test suite: 2,079 tests collected (`pytest --collect-only`, 2026-10-20), run by `make test` with no API keys. CI
(`.github/workflows/ci.yml`) runs lint, mypy --strict on `engine/`, and pytest.

### 5.1 Cost and time per unit

| Item | Rate | Source |
|---|---|---|
| Speech to text | **$0.0043 per audio minute** (Deepgram nova-2), paid once per upload | Billed rate of my own request on 2026-10-18 (`SOURCES.md`) |
| Language model | **~$0.0004 per instruction** at paid gpt-oss-120b rates (1,581 + 293 tokens, live). Cache hits and rule-answered instructions (undo, redo, roles) cost 0. Actually paid: $0 (Groq free tier) | `testpack/i9_live_run_2026-10-19/manifest.json` |
| Render | $0 extra (own compute) | |
| Hosting | ~$3.10 per day (EC2 + disk + IP, Sydney) | `deploy/README.md` §8 |

Example: a 5-minute video with 10 parsed instructions costs about $0.022 STT + $0.004 LLM = **about $0.005 per
minute of video edited**. That is computed from the rates above, not billed. One live run (a 15 s clip, one
instruction) was estimated at $0.0015 in its manifest.

## 6. What does not work, and why

- **Auto-captions are not proven live yet.** They were built last (`fe1210d`, ADR-0016) and pass unit and render
  tests, but no live session has run them. "Make the captions bigger" after auto-captioning asks which caption and
  lists every one: there is no style for all auto captions at once.
- **No 60-minute latency run (O2).** Uploads aren't streamed: intake and render hold the whole file in memory
  (`app/jobs/intake.py`, `app/jobs/render.py`), so the server caps uploads at 1 GiB, and a 60-minute 1080p file
  needs re-encoding first.
- **No OpenTimelineIO export (O3).** Not built.
- **No 40 scripted scenarios in CI (O4).** CI runs 2,079 unit, integration and end-to-end tests with mock adapters,
  but the 18 session files run only live against the API.
- **Daily LLM cap, and no fallback for it.** Groq's free tier allows 200k tokens per day per model (about one
  fresh parse every 24 minutes). The fallback model covers bad output only, not a 429. The server ran gpt-oss-20b
  for the first live runs, and 20b read two hard-case steps differently from 120b (H3 step 7, H6 step 3); the
  engine handled both safely (rejects, nothing applied), but with a less helpful code. Since 2026-10-20 the server
  runs 120b with 20b as the fallback, so once 120b's daily quota is spent, uncached instructions are rejected with
  `PROVIDER_UNAVAILABLE` until the reset.
- **H4 and H7 not re-run live** after their fixes, for the same reason. Their proof is unit tests on recorded real
  parses (`tests/unit/test_recorded_parses.py`).
- **Overlapping speech can't be shown on real audio.** Deepgram nova-2 on mono audio drops overlapped words, so
  `OVERLAPPING_SPEECH` and `POSSIBLE_LABEL_SWAP` are proven on crafted transcripts only. The swap check is a
  heuristic: it misses a swap at a sentence end or after a long pause.
- **I3 Partial:** the largest uploads (~500 MiB) take about 3 s to read into the spool before the 202.
- **I9 Partial:** only renders carry a manifest; intake and instruction answers do not.
- **The parse cache key has no model or prompt version.** After a prompt or model change, stale parses replay
  until their rows are deleted by hand.
- **Anchor-placed music has no output frames in the Timeline.** Music goes under the whole video only
  (`UNSUPPORTED` otherwise), and its seed stays in the history, not in the Timeline.
- **Ordering with several workers.** Two instructions sent to one session in quick succession are applied under
  the session's row lock, but not necessarily in the order sent if more than one RQ worker runs. Not live today:
  Compose runs one worker (ADR-0008).
- **Operations on the live server:** Postgres has no backups; download links can expire early because they're
  signed with the instance role's temporary credentials; a client disconnecting mid-upload logs a harmless 500;
  the instance has a stop guard set for 2026-10-27 23:59 IST, which must be extended if the review runs longer.

## 7. What I would do next

1. Run auto-captions live (`sessions/auto_captions.yaml`, router-only, 0 LLM parses) and re-run hard_04, which
   would close M6. Then a style for all auto captions at once ("make the captions bigger").
2. Stream storage (`ObjectStore.put_file` / `get_to_path`). This lifts the 1 GiB cap, closes I3, and makes the
   60-minute latency run (O2) possible.
3. Fall back to another provider on a daily-limit 429, and add the model and prompt version to the parse-cache key.
   Then re-run H3, H4, H6 and H7 live on 120b.
4. Run all session files with the mock parser in CI as scripted scenarios with expected results, and grow them to
   40+ (O4).
5. OpenTimelineIO export from the replayed Timeline (O3): clips from segments, captions as markers.
6. Manifests for intake and instruction results (I9); move the music seed into `MusicAsset` and give anchored music
   output frames.
7. The 20-cut word-clipping listening check, and Postgres backups on the server.
