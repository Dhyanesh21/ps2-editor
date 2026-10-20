# Hard-case runs (sheet 6, H1-H7), 2026-10-20

Runner output copied as written by `python -m runner`, failed runs included. Only the presigned query strings of
S3 download links were replaced with `?<signed query removed>` (they carried the server's temporary credentials).
Sessions are in `sessions/hard_0N.yaml`.

| Case | Run folder | Where | Result |
|---|---|---|---|
| H1 | `hard_01/`, `rerun/hard_01/`, `rerun_adr15/hard_01/` | laptop, live Deepgram + Groq | pass, 3 runs |
| H2 | `hard_02/` | laptop, live | pass |
| H3 | `hard_03/` | laptop, live | fail steps 1, 2, 7 (before fix 8e20979) |
| H3 | `server/20261020T135905Z-624723/` | AWS, gpt-oss-20b | fail step 7 only: "Add a caption at 5:00" read as NOT_AN_EDIT, not OUT_OF_RANGE |
| H4 | `hard_04/` | laptop, live | fail steps 1, 3, 5 (before prompt fix 9074f1e); not re-run live since |
| H5 | `rerun/hard_05/` | laptop, live | pass |
| H6 | `hard_06/`, `rerun/hard_06/` | laptop, live | fail 1-3, then 2-3 |
| H6 | `server/20261020T140141Z-1de88b/`, `…143627Z-2a2310/`, `…143815Z-fc9b83/`, `…155642Z-22ed64/` | AWS, gpt-oss-20b | fail step 3 only: the 3-part instruction applies nothing and names the failing part, code NOTHING_TO_TARGET instead of SPEED_OUT_OF_LIMITS |
| H7 | `rerun/hard_07/`, `hard_07_vfr/`, `rerun/hard_07_vfr/` | laptop, live | roles step passes; later steps stopped by PROVIDER_UNAVAILABLE (Groq daily cap); VFR_NORMALISED raised at intake |
| C2 | `server/20261020T134349Z-d4ff35/`, `server/20261020T155217Z-23617f/` | AWS | worked_example pass, all 8 steps |

`stale_parses_before_prompt_fix.json` and `stale_parse_cut_everything.json` are the cached parses that replayed
after a prompt change (the parse-cache key has no prompt version, REPORT.md §6).
