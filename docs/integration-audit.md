# Integration Standard audit (I1 to I10)

Each point below is the Submission Form's own wording (sheet 4, "Integration Standard - 2 marks each (20)"), then the status and what backs it. Yes = 2, Partial = 1, No = 0.
`tests/unit/test_integration_audit.py` checks that every file and test named here exists, that the marks add up, and that the wording is the form's. It does not judge whether the evidence is enough: that is for the reader.

**Marks claimed: 18 / 20**

### I1 — One-command start and test
> docker compose up starts the service and everything it needs (database, storage, local test servers). One command runs all tests (unit, integration and at least one end-to-end) with no API keys. A .env.example lists every setting.

**Status: Yes**

Contract, clause by clause (the assessor's wording on the left):

| Clause | Verdict | Evidence |
|---|---|---|
| `docker compose up` starts the service | Met | Bare `docker compose up -d` from a clean checkout with no `.env` (run recorded below). Compose now loads `.env.example` as the baseline and an optional `.env` on top: `tests/unit/test_compose_and_env.py::test_the_example_is_the_baseline_and_a_dot_env_is_optional`, `tests/unit/test_compose_and_env.py::test_every_variable_compose_interpolates_has_a_default`, `tests/unit/test_compose_and_env.py::test_each_default_is_the_value_in_env_example_so_the_two_cannot_drift`, and real `docker compose config` on a copy with no `.env`: `tests/unit/test_compose_and_env.py::test_docker_compose_resolves_the_file_with_no_env_file_at_all` |
| ... and all required dependencies, including the database and storage | Met | `docker-compose.yml` has postgres, redis and seaweedfs (S3-compatible) beside api and worker, each with a healthcheck, and api and worker wait for the three: `tests/unit/test_compose_and_env.py::test_compose_starts_the_service_and_everything_it_needs`, `tests/unit/test_compose_and_env.py::test_every_service_can_say_when_it_is_healthy`, `tests/unit/test_compose_and_env.py::test_the_api_and_worker_wait_for_the_three_they_use_to_be_healthy`; `GET /ready` against the real three: `tests/integration/test_ready_services.py::test_ready_is_200_when_postgres_redis_and_storage_all_answer` |
| ... and local test servers | Met, as read here | The local servers are SeaweedFS (S3), Postgres and Redis in compose. The tests start throwaway local HTTP servers of their own: `tests/unit/test_callbacks.py::test_a_real_receiver_can_check_the_signature_of_what_arrives`, `tests/unit/test_url_fetch.py::test_the_real_transport_connects_to_the_given_address_and_sends_the_original_host`. There is no separate mock-provider server: the mock speech and language adapters run in-process. |
| One command runs the unit tests | Met | `make test` runs `docker compose exec ... pytest` in the api container: `tests/unit/test_compose_and_env.py::test_make_test_runs_every_test_in_the_container_with_integration_required` |
| ... the integration tests | Met | `tests/integration/` runs with `REQUIRE_INTEGRATION=1`, so a missing service fails and never skips: `tests/integration/test_storage_seaweedfs.py::test_put_get_exists_round_trip`, `tests/integration/test_idempotency_postgres.py::test_twelve_simultaneous_requests_with_one_key_let_exactly_one_through`, `tests/integration/test_ready_services.py::test_ready_names_redis_alone_when_redis_is_unreachable` |
| ... and at least one end-to-end test | Met, with a limit | `tests/unit/test_api_render_e2e.py::test_typed_render_makes_a_playable_file_that_matches_the_timeline` and `tests/unit/test_api_render_e2e.py::test_two_edits_an_undo_and_an_explicit_render_with_a_safe_retry` go upload, intake, edit, render, download through the HTTP API with real ffmpeg. They run in-process (a fake queue, an in-memory store, SQLite), not through the compose worker. A run through the real worker, Postgres and SeaweedFS was done by hand earlier and is not automated: with a key in `.env` the worker would call a paid speech service. |
| ... without API keys | Met | `make test` blanks `DEEPGRAM_API_KEY` and `GROQ_API_KEY`: `tests/unit/test_compose_and_env.py::test_make_test_blanks_every_provider_key_so_a_key_in_env_cannot_reach_a_paid_api`; an empty `STT_PROVIDER` or `LLM_PROVIDER` means the mock; a clean checkout has no keys at all |
| `.env.example` must list every setting | Met | `tests/unit/test_settings_from_env.py::test_every_setting_is_listed_in_env_example`, `tests/unit/test_settings_from_env.py::test_env_example_has_no_name_the_code_never_reads`, `tests/unit/test_settings_from_env.py::test_env_example_lists_the_default_the_code_uses`, `tests/unit/test_compose_and_env.py::test_env_example_holds_placeholders_only` |

Caveats:
- The baseline `.env.example` holds public placeholder secrets (`API_TOKEN`, `CALLBACK_HMAC_KEY`). A stack started without a `.env` is open to anyone who has read the repository; set real values in `.env` for anything beyond a local try-out (the README says so).
- `env_file` with `required: false` needs Docker Compose 2.24 or newer.
- Run 2026-10-19, from a clean checkout (the repository's files, no `.env`, no provider keys, and no images or volumes left from earlier runs): bare `docker compose up -d` built the images and exited 0; `GET /ready` answered 200 with database, redis and storage `ok`; the placeholder token from `.env.example` was accepted and a request with no token got 401. Separately, `make test` in that stack exited 0: 1597 passed, 2 skipped (the docker CLI is not inside the test container, so the real `docker compose config` check skips there and runs on the host; the form's workbook is not committed, so the wording check skips). An earlier attempt re-used images from a previous run and so tested old code; it was discarded and redone after `docker compose down -v --rmi local`.

### I2 — Documented HTTP API
> An openapi.yaml (OpenAPI 3.1) that matches the running service exactly. All routes under /api/v1/.

**Status: Yes**

Evidence:
- `openapi.yaml`
- `app/api/openapi.py`
- `scripts/export_openapi.py`
- `tests/unit/test_openapi_contract.py::test_the_committed_file_is_exactly_what_the_app_generates_now`
- `tests/unit/test_openapi_contract.py::test_the_running_service_serves_the_same_document_as_the_file`
- `tests/unit/test_openapi_contract.py::test_it_is_openapi_3_1`
- `tests/unit/test_openapi_contract.py::test_every_route_but_the_probes_is_under_api_v1`
- `tests/unit/test_api_routes.py::test_every_route_but_the_probes_lives_under_api_v1`
- `tests/unit/test_openapi_contract.py::test_every_post_declares_the_idempotency_key_header`
- `tests/unit/test_openapi_contract.py::test_the_upload_route_declares_both_ways_in_and_the_callback`
- `tests/unit/test_openapi_contract.py::test_every_v1_operation_declares_the_error_envelope_for`
- `tests/unit/test_openapi_contract.py::test_a_job_view_answers_as_declared`
- `tests/unit/test_openapi_contract.py::test_an_invalid_request_answers_as_declared`
- `tests/unit/test_openapi_contract.py::test_the_export_script_writes_the_same_text`

Not proven, and caveats:
- Real answers are validated against the declared schemas for 401, 422, 429, 202, 200 (job, timeline) and `/ready`; the other success shapes are generated from the same models but not each validated against a live answer.
- 404, 409 and 503 are not declared per route; every error answer is the one envelope.

### I3 — Background jobs
> Anything slower than 2 seconds runs as a job: POST returns 202 with a job_id; GET /api/v1/jobs/{job_id} returns status (queued, running, succeeded, failed), progress 0-100 and result links. Optional callback URL, signed with HMAC-SHA256 in an X-IncuBrix-Signature header.

**Status: Partial**

Contract, clause by clause:

| Clause | Verdict | Evidence |
|---|---|---|
| Anything slower than two seconds runs as a job | **Partly met** | Every instruction is now a job the route waits for 1.8 s (ADR-0008); a model-backed instruction ran 1.93 to 2.51 s live and became a 202 every time. Uploads (ADR-0010): the file is read in one pass into a spool shared with the worker and stored by the intake job, so the request no longer waits for the S3 write: `tests/unit/test_api_routes.py::test_the_uploaded_original_waits_unchanged_and_nothing_is_written_to_storage_yet`, `tests/unit/test_intake_job.py::test_the_job_stores_the_spooled_original_unchanged_and_removes_the_spool_file`, `tests/unit/test_upload_stream.py::test_the_file_part_lands_in_the_spool_byte_for_byte_whatever_the_chunking`. Not met: the largest uploads (about 500 MiB) still take about 3 s to read into the spool (measurements below). |
| POST returns 202 with a job_id | Met | upload, URL and render: `tests/unit/test_api_routes.py::test_an_upload_answers_202_with_a_job_and_queues_intake`, `tests/unit/test_api_routes.py::test_a_url_answers_202_and_queues_a_fetch_without_touching_the_network`, `tests/unit/test_api_routes.py::test_a_render_answers_202_and_queues_the_job_with_the_current_timeline`; an instruction that outlasts the wait: `tests/unit/test_instruction_jobs.py::test_a_slow_instruction_is_a_202_with_the_job_id_and_the_location`, `tests/unit/test_openapi_contract.py::test_a_slow_instruction_answers_as_declared` |
| ... and a quick instruction answers 200 with the full answer | Met | `tests/unit/test_instruction_jobs.py::test_a_quick_instruction_is_a_200_with_the_full_answer`, `tests/unit/test_instruction_jobs.py::test_a_job_that_finishes_part_way_through_the_wait_is_still_a_200`, `tests/unit/test_instruction_jobs.py::test_the_route_waits_the_whole_budget_before_giving_up_and_no_longer`, `tests/unit/test_instruction_jobs.py::test_a_slow_typed_render_starts_its_render_inside_the_job_and_says_so`, `tests/unit/test_api_render_e2e.py::test_both_shapes_of_an_instruction_answer_lead_to_the_same_render` |
| GET `/api/v1/jobs/{job_id}` returns status (queued, running, succeeded, failed) | Met | `tests/unit/test_api_routes.py::test_the_stored_status_is_shown_with_the_form_s_four_words`, `tests/unit/test_instruction_jobs.py::test_the_polled_job_is_running_then_succeeded_with_the_answer_as_its_result` |
| ... progress from 0 to 100 | Met | `tests/unit/test_api_routes.py::test_progress_is_a_whole_number_from_0_to_100` |
| ... and result links | Met | `tests/unit/test_api_routes.py::test_a_succeeded_render_links_to_every_file_it_made`; an instruction job's answer is its `result`: `tests/unit/test_instruction_jobs.py::test_only_an_instruction_job_has_a_result`, `tests/unit/test_openapi_contract.py::test_a_finished_instruction_job_answers_as_declared` |
| An optional callback URL is signed with HMAC-SHA256 in `X-IncuBrix-Signature` | Met, for upload, URL, render and instruction | `tests/unit/test_callbacks.py::test_the_signature_is_hmac_sha256_of_the_raw_body_in_the_documented_form`, `tests/unit/test_callbacks.py::test_a_real_receiver_can_check_the_signature_of_what_arrives`; the instruction route reuses the same registration and delivery code: `tests/unit/test_instruction_jobs.py::test_an_instruction_can_ask_for_a_callback_and_the_delivery_waits_for_the_job`, `tests/unit/test_instruction_jobs.py::test_the_callback_body_is_the_job_view_with_the_answer_and_the_signature_verifies`, `tests/unit/test_instruction_jobs.py::test_a_callback_for_a_slow_instruction_is_not_sent_until_the_job_has_ended`, `tests/unit/test_instruction_jobs.py::test_every_keyword_the_instruction_callback_gives_the_queue_is_one_rq_takes`, `tests/unit/test_instruction_jobs.py::test_a_callback_url_that_is_not_allowed_is_refused_before_any_job_exists`, `tests/unit/test_instruction_jobs.py::test_the_same_key_with_a_callback_replays_and_registers_one_callback` |

Idempotency holds on both instruction paths: `tests/unit/test_instruction_jobs.py::test_the_same_key_replays_the_200_answer_and_queues_one_job`, `tests/unit/test_instruction_jobs.py::test_the_same_key_replays_the_202_and_the_same_job_id_and_queues_one_job`, `tests/unit/test_instruction_jobs.py::test_a_failure_releases_the_key_so_a_retry_runs_again`. Failures: `tests/unit/test_instruction_jobs.py::test_a_failure_inside_the_wait_is_the_error_envelope_with_the_registry_status`, `tests/unit/test_instruction_jobs.py::test_a_job_that_fails_after_a_202_shows_failed_with_the_registry_error`, `tests/unit/test_instruction_jobs.py::test_a_job_stopped_by_the_queue_is_a_retryable_timeout`.

Execution trace, with measurements (2026-10-19; AMD Ryzen 7 7735HS, 16 cores, Docker on WSL2; real worker, Redis, Postgres, SeaweedFS and the real language model unless noted):

| Route | What runs before it answers | Measured | Result |
|---|---|---|---|
| `POST .../instructions` | `app/jobs/instructions.py::submit_instruction` queues `instruction_job`; the route polls up to `INSTRUCTION_WAIT_S` | Before the worker preloaded its modules: 6 model-backed instructions all 202 (POST 1.82 to 1.85 s, job done 1.93 to 2.51 s); 4 parse-cache repeats and 3 rule-only all 200 in 0.82 to 1.09 s. After the preload (`app/worker_settings.py`): 8 new model-backed instructions, 7 answered 200 in 1.23 to 1.79 s and 1 answered 202 (POST 1.87 s, done 2.09 s), two of the eight being the model's rate limit returned as a rejected answer; 4 cache repeats and 3 rule-only all 200 in 0.17 to 0.33 s | Job |
| `POST /api/v1/videos`, a file | before (until ADR-0010): `submit_upload` stored the bytes in S3 inline | `put_source` to SeaweedFS, 3 runs each, median: 10 MiB 0.16 s; 50 MiB 2.37 s; 100 MiB 2.33 s; 250 MiB 3.68 s | Inline write over two seconds from about 50 MiB |
| `POST /api/v1/videos`, a file | now: `app/api/upload_stream.py::receive_upload` writes the file part into the spool in one pass; `submit_upload` queues `intake_job`, which stores it | POST until the 202, measured inside the api container (no Docker port forwarding), 3 runs each: 50 MiB 0.31-0.42 s; 100 MiB 0.61-0.88 s; 250 MiB 1.30-1.75 s; 500 MiB 2.84-2.97 s (one outlier 9.94 s while the worker stored an earlier upload) | **Job; the request is within two seconds up to about 300 MiB, about 3 s at 500 MiB** |
| `POST /api/v1/videos`, a URL | `app/jobs/fetch.py::submit_url` checks the URL's shape (no network) and queues `fetch_job` | not timed: no network or storage work | Job |
| `POST /api/v1/sessions/{id}/render` | `app/jobs/render.py::submit_render` checks the rows and queues `render_job` | not timed: one row read and one queue call | Job |
| `POST /api/v1/sessions` | `app/jobs/sessions.py::create_session` reads the transcript and builds the state | median 31.6 ms, max 132 ms, 20 runs, 2453-word meeting, in-process with SQLite | Inline |
| `GET .../timeline`, `GET .../history` | `app/jobs/sessions.py::get_timeline` replays the history on each call | median 8.5 ms and 12.0 ms, 20 runs each, 5 edits, same transcript, in-process | Inline |
| `GET /api/v1/jobs/{id}` | one job row, its stored result, and up to six storage `exists` calls | not timed | Inline |

The split is pinned by `tests/unit/test_openapi_contract.py::test_the_routes_that_answer_202_are_exactly_the_ones_that_start_a_job` and `tests/unit/test_openapi_contract.py::test_every_other_v1_route_answers_inline_and_none_is_unclassified`.

The exact remaining gap: storing the original is now the intake job's work (ADR-0010), but reading a very large body into the spool still takes about 3 s at 500 MiB (the limit is 512 MiB), so the largest uploads answer in more than two seconds. A raw-body upload route (no multipart parsing) would close it and is recorded in ADR-0010 as the next step. `tests/unit/test_integration_audit.py::test_background_jobs_stay_partial_while_the_largest_uploads_take_over_two_seconds` keeps the status honest.

The worker now preloads the job modules (`app/worker_settings.py`, `rq worker -c app.worker_settings`), which removed about 0.65 s of re-import per job: `tests/unit/test_worker_preload.py::test_importing_the_worker_settings_loads_every_module_the_queue_runs`, `tests/unit/test_worker_preload.py::test_preloading_builds_no_engine_no_connection_and_no_cached_client`, `tests/unit/test_worker_preload.py::test_the_compose_worker_command_uses_the_preload_module`. The price is process isolation: the modules are shared by every job for as long as the worker lives, so nothing process-wide may be built at import time (the second test holds that line). With the real model a model-backed instruction is now mostly a 200, but a slower call still becomes a 202.

### I4 — Safe retries
> An Idempotency-Key header on every POST: sending the same request twice with the same key returns the same job and never does the work twice.

**Status: Yes**

Evidence:
- `tests/unit/test_idempotency.py::test_the_same_key_and_request_replays_the_first_answer_and_queues_once`
- `tests/unit/test_idempotency.py::test_a_repeated_upload_with_one_key_is_stored_and_queued_once`
- `tests/unit/test_idempotency.py::test_a_repeated_session_start_with_one_key_makes_one_session`
- `tests/unit/test_idempotency.py::test_a_repeated_typed_render_queues_one_render_and_applies_one_instruction`
- `tests/unit/test_idempotency.py::test_the_same_key_with_another_body_is_refused`
- `tests/unit/test_idempotency.py::test_a_duplicate_while_the_first_is_running_is_a_retryable_conflict`
- `tests/integration/test_idempotency_postgres.py::test_twelve_simultaneous_requests_with_one_key_let_exactly_one_through`
- `tests/unit/test_openapi_contract.py::test_every_post_declares_the_idempotency_key_header`
- `docs/decisions/0006-idempotency-claimed-in-postgres.md`

Not proven, and caveats:
- The header is optional: a POST without a key is simply a new request (`test_without_a_key_every_post_is_new`). The key is honoured on every POST route; it is not demanded.

### I5 — Clear errors
> Errors are JSON: {"error": {"code", "message", "retryable", "details"}}. Codes are UPPER_SNAKE_CASE and listed in the README.

**Status: Yes**

Evidence:
- `tests/unit/test_error_registry.py::test_every_code_in_app_is_an_error_in_the_registry_or_a_known_warning`
- `tests/unit/test_error_registry.py::test_codes_are_upper_snake_case`
- `tests/unit/test_error_registry.py::test_every_code_has_a_row_in_the_readme_table`
- `tests/unit/test_error_registry.py::test_the_readme_table_names_no_code_the_registry_lacks`
- `tests/unit/test_error_registry.py::test_each_raised_code_leaves_as_the_registry_envelope`
- `tests/unit/test_error_registry.py::test_a_code_missing_from_the_registry_is_an_internal_error_not_a_made_up_status`
- `tests/unit/test_api_errors.py::test_no_response_from_the_api_uses_the_framework_detail_shape`
- `tests/unit/test_api_errors.py::test_a_failed_job_error_has_the_same_four_fields_as_a_failed_request`
- `tests/unit/test_openapi_contract.py::test_our_422_is_the_envelope_and_the_frameworks_default_is_gone`
- `README.md`

### I6 — Configuration
> All settings, paths, model names and limits come from environment variables or a config file. No hard-coded paths or keys.

**Status: Yes**

Evidence:
- `tests/unit/test_settings_from_env.py::test_every_setting_is_set_by_the_environment`
- `tests/unit/test_settings_from_env.py::test_every_setting_is_listed_in_env_example`
- `tests/unit/test_settings_from_env.py::test_env_example_lists_the_default_the_code_uses`
- `tests/unit/test_settings_from_env.py::test_settings_read_the_environment_not_a_file_in_the_working_directory`
- `tests/unit/test_settings_from_env.py::test_no_model_name_is_written_into_the_code_outside_the_settings`
- `tests/unit/test_settings_from_env.py::test_no_path_is_written_into_the_code_outside_the_settings`

Not proven, and caveats:
- Product rules the brief fixes (speeds 0.25x to 4x, silences shortened to 250 ms, caption minimum 0.7 s) are constants in the code, not settings.

### I7 — Files in, files out
> Inputs accepted as an upload or a URL. Outputs saved to S3-compatible storage (MinIO in the compose file is fine) and returned as download links.

**Status: Yes**

Evidence:
- `tests/unit/test_api_routes.py::test_an_upload_answers_202_with_a_job_and_queues_intake`
- `tests/unit/test_api_routes.py::test_the_uploaded_original_waits_unchanged_and_nothing_is_written_to_storage_yet`
- `tests/unit/test_intake_job.py::test_the_job_stores_the_spooled_original_unchanged_and_removes_the_spool_file`
- `tests/unit/test_api_routes.py::test_a_url_answers_202_and_queues_a_fetch_without_touching_the_network`
- `tests/unit/test_url_fetch.py::test_a_fetched_file_is_stored_unchanged_and_goes_through_intake`
- `tests/unit/test_url_fetch.py::test_a_name_that_resolves_inward_is_refused_before_any_connection`
- `tests/unit/test_render_job.py::test_outputs_are_stored_under_renders_job_id`
- `tests/unit/test_api_routes.py::test_a_succeeded_render_links_to_every_file_it_made`
- `tests/integration/test_render_seaweedfs.py::test_render_outputs_round_trip_through_seaweedfs`
- `tests/integration/test_storage_seaweedfs.py::test_presigned_url_serves_the_bytes`

Not proven, and caveats:
- Storage is SeaweedFS in compose; the AWS path (empty `S3_ENDPOINT_URL`) is checked by client configuration only, never run against real S3.
- An upload is streamed from the request into the spool and stored by the intake job (ADR-0010); the job still reads it into memory once to store it (capped at `MAX_UPLOAD_BYTES`, 512 MiB by default).

### I8 — Logs and health
> Structured JSON logs with timestamp, level, job_id and the X-Correlation-Id from the request. GET /health and GET /ready endpoints.

**Status: Yes**

Evidence:
- `tests/unit/test_logging.py::test_a_line_is_one_json_object_with_the_basic_fields`
- `tests/unit/test_logging.py::test_job_id_and_correlation_id_appear_only_when_bound`
- `tests/unit/test_logging.py::test_the_id_sent_by_the_caller_is_echoed`
- `tests/unit/test_logging.py::test_each_request_is_logged_once_with_its_id_status_and_duration`
- `tests/unit/test_logging.py::test_a_queued_job_is_given_the_id_of_the_request_that_queued_it`
- `tests/unit/test_logging.py::test_a_failing_job_logs_its_job_id_and_the_requests_correlation_id`
- `tests/unit/test_logging.py::test_a_secret_in_a_message_is_replaced`
- `tests/unit/test_ready.py::test_when_everything_answers_it_is_200_and_says_what_it_checked`
- `tests/unit/test_ready.py::test_postgres_down_is_a_503_naming_only_the_database`
- `tests/unit/test_ready.py::test_a_check_that_hangs_is_reported_as_a_timeout_within_the_limit`
- `tests/unit/test_ready.py::test_health_stays_a_plain_liveness_check_while_everything_is_down`
- `tests/integration/test_ready_services.py::test_ready_is_200_when_postgres_redis_and_storage_all_answer`
- `tests/integration/test_ready_services.py::test_ready_names_redis_alone_when_redis_is_unreachable`

### I9 — Output manifest
> Every result includes a JSON manifest: which models/providers and versions were used, settings, seed, timings, cost estimate, warnings, and licence/rights information.

**Status: Partial**

A real result was inspected (2026-10-19): an upload, an edit and a render through the HTTP API with real ffmpeg 8.0.1 and the mock providers; its manifest has the keys `applied_groups, cost_estimate, files, job_id, models, output, rights, schema, settings, sync, timeline_hash, timings_ms, video_id, warnings`. There was no formal schema, so `schemas/render-manifest.schema.json` now states one, and real manifests are validated against it.

Contract, clause by clause:

| Clause | Verdict | Evidence |
|---|---|---|
| Every result includes a JSON manifest | Met for render results; none exists for other outputs | Every succeeded render links `manifest` and each link resolves: `tests/unit/test_manifest_schema.py::test_every_succeeded_render_links_its_manifest_and_every_link_resolves`, `tests/unit/test_api_routes.py::test_a_succeeded_render_links_to_every_file_it_made`. An intake job and an instruction answer produce no manifest; if the form means those as well, this clause is not met. |
| Models/providers and versions used | Met | Speech to text: intake records what made the words, from the provider's own answer (`metadata.model_info`), and the manifest reads that record: `tests/unit/test_media_stt.py::test_deepgram_says_which_model_and_version_made_the_transcript`, `tests/unit/test_intake_job.py::test_the_transcript_records_which_speech_model_made_it`, `tests/unit/test_render_job.py::test_manifest_names_the_speech_model_intake_really_used`; a video from an older intake is marked "not recorded at intake" (`tests/unit/test_render_job.py::test_an_older_intake_s_speech_model_is_marked_not_recorded`). Language model: `models.llm.used` lists each model the session's instructions really called, with calls and tokens (`tests/unit/test_parser_llm.py::test_the_client_counts_each_model_s_calls_and_tokens`, `tests/unit/test_session_service.py::test_a_session_adds_up_the_tokens_its_instructions_used`); Groq names a model by its id only, so the id is its version. Plus the real ffmpeg version and embeddings as none with a reason (`tests/unit/test_manifest_schema.py::test_the_models_say_provider_model_and_version_for_each_tool`). Live, 2026-10-19: `testpack/i9_live_run_2026-10-19/manifest.json` names deepgram nova-2 `2-general-nova 2024-01-06.5664` and 1 call to `openai/gpt-oss-120b` (1581 + 293 tokens) |
| Settings | Met | `tests/unit/test_manifest_schema.py::test_a_real_render_through_the_api_has_a_valid_manifest_with_every_category`: `settings` holds the preset, video and audio encoding, music seeds and preview flag |
| Seed | Met | `settings.music_seeds` (generated music is the only randomness; `{}` when there is none): `tests/unit/test_render_job.py::test_music_seed_round_trips_into_the_manifest` |
| Timings | Met | measured per stage with an injected clock: `tests/unit/test_render_job.py::test_timings_use_the_injected_clock` |
| Cost estimate | Met | Itemised, with currency, a total and a note. Speech to text: source minutes times `STT_USD_PER_MINUTE` (`tests/unit/test_render_job.py::test_cost_is_zero_for_the_mock_and_minutes_times_a_rate_for_deepgram`). Language model: the session's tokens times each model's rate from `LLM_USD_PER_MTOK` (Groq's model pages, SOURCES.md), included in `total_usd`: `tests/unit/test_render_job.py::test_llm_cost_is_each_model_s_tokens_times_its_rate`; a model without a price, or a session from before tokens were counted, is `null` and says why (`tests/unit/test_render_job.py::test_a_model_without_a_price_has_a_null_cost_and_says_so`, `tests/unit/test_render_job.py::test_a_session_from_before_tokens_were_kept_has_a_null_llm_cost`). Live: 1581 x 0.15 + 293 x 0.60 per million = 0.000413 USD, total 0.001488 USD with speech to text. Errs high: cached prompt tokens are counted at the full rate |
| Warnings | Met | `tests/unit/test_manifest_schema.py::test_undeclared_rights_are_a_warning_in_the_manifest`, `tests/unit/test_render_job.py::test_timeline_warnings_are_carried_into_the_manifest` |
| Licence/rights information | Met | source video declared or flagged, music, and a licence for every model and tool: `tests/unit/test_manifest_schema.py::test_declared_rights_are_recorded_and_raise_no_warning`, `tests/unit/test_render_job.py::test_rights_not_declared_is_a_warning_and_declared_rights_are_not` |

Schema checks: `tests/unit/test_manifest_schema.py::test_the_schema_is_itself_a_valid_json_schema`, `tests/unit/test_manifest_schema.py::test_the_schema_rejects_a_manifest_missing_a_category`, `tests/unit/test_manifest_schema.py::test_the_manifest_of_a_render_job_run_directly_is_valid_too`.

Remaining gap: only a render produces a manifest. An intake job and an instruction answer have none; if the form's "every result" means those too, the first clause is not met, which is why I9 stays Partial. Fixed 2026-10-19: models and versions as really used, and the language model's priced line.

### I10 — Batch runner
> A command-line tool that runs a folder or file of test inputs against the API and writes all results to one folder. We use this to test every submission the same way.

**Status: Yes**

Re-judged in Phase 6 when `runner/` was added (2026-10-19). Contract, clause by clause:

| Clause | Verdict | Evidence |
|---|---|---|
| A command-line tool | Met | `python -m runner <session.yaml \| folder> --base-url URL [--out results/<run_id>/]` (`runner/__main__.py`); exit 0 only when every session passes. Token from `--token`, `API_TOKEN` or `.env`, never printed or written to results |
| ... that runs a folder or file of test inputs | Met | a session file is a video and its steps (instruction, optional `answer:`, expected status, code, length, render sync); a folder runs every `.yaml` in name order: `tests/unit/test_runner_session.py::test_a_folder_runs_every_yaml_in_name_order`, `tests/unit/test_runner_session.py::test_a_bad_session_file_names_the_field_that_is_wrong` |
| ... against the API | Met | every POST (upload, session, instruction, answer, render) goes through one helper that takes the 200 answer or polls the 202 job, with `Idempotency-Key` and `X-Correlation-Id` on POSTs only: `tests/unit/test_runner_follow.py::test_a_202_is_polled_until_succeeded_and_the_result_is_the_answer`, `tests/unit/test_runner_follow.py::test_a_render_202_ends_with_the_job_view_and_its_links`, `tests/unit/test_runner_follow.py::test_post_carries_idempotency_key_and_correlation_id_and_polls_carry_neither`; against the real app in-process, whichever path each step takes: `tests/unit/test_runner_against_api.py::test_the_same_step_either_way_gives_the_same_final_answer`, `tests/unit/test_runner_against_api.py::test_the_worked_example_session_renders_and_passes_sync` |
| ... and writes all results to one folder | Met | `<out>/<session>/results.json` and `<out>/<session>/timeline.json` for every session and one `<out>/summary.json`: `tests/unit/test_runner_session.py::test_every_result_of_a_run_lands_in_one_folder` |
| We use this to test every submission the same way | Met, with a limit | Live run of the whole `sessions/` folder against the compose stack (real worker, Postgres, SeaweedFS, Deepgram and the language model), all three sessions passing, results copied to `testpack/phase6/live_folder/` |

Caveats:
- The inputs must be in our session format (`sessions/*.yaml`, documented in the README); a submission's own test inputs in another format would need converting.
- The language model's free tier allows about 3 parses a minute. A busy model comes back as a rejected `PROVIDER_UNAVAILABLE` answer, which the runner waits out and sends again under a new key (`tests/unit/test_runner_session.py::test_a_busy_language_model_is_waited_out_and_sent_again_with_a_new_key`); a long batch is slow, not wrong.
- `tests/unit/test_integration_audit.py::test_the_batch_runner_claim_matches_the_runner` keeps the claim tied to the code: I10 can claim a runner only while `runner/__main__.py` exists.
