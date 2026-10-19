# Integration Standard audit (I1 to I10)

Each point below is the Submission Form's own wording (sheet 4, "Integration Standard - 2 marks each (20)"), then the status and what backs it. Yes = 2, Partial = 1, No = 0.
`tests/unit/test_integration_audit.py` checks that every file and test named here exists, that the marks add up, and that the wording is the form's. It does not judge whether the evidence is enough: that is for the reader.

**Marks claimed: 16 / 20**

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
| Anything slower than two seconds runs as a job | **Not met** | See the execution trace below: the instruction route calls the language model inline and no job path exists for it. |
| POST returns 202 with a job_id | Met, for the routes that start a job | `tests/unit/test_api_routes.py::test_an_upload_answers_202_with_a_job_and_queues_intake`, `tests/unit/test_api_routes.py::test_a_url_answers_202_and_queues_a_fetch_without_touching_the_network`, `tests/unit/test_api_routes.py::test_a_render_answers_202_and_queues_the_job_with_the_current_timeline`, `tests/unit/test_openapi_contract.py::test_the_routes_that_answer_202_are_exactly_the_ones_that_start_a_job` |
| GET `/api/v1/jobs/{job_id}` returns status (queued, running, succeeded, failed) | Met | `tests/unit/test_api_routes.py::test_the_stored_status_is_shown_with_the_form_s_four_words`, `tests/unit/test_openapi_contract.py::test_a_job_view_answers_as_declared` |
| ... progress from 0 to 100 | Met | `tests/unit/test_api_routes.py::test_progress_is_a_whole_number_from_0_to_100` |
| ... and result links | Met | `tests/unit/test_api_routes.py::test_a_succeeded_render_links_to_every_file_it_made`, `tests/unit/test_api_routes.py::test_a_failed_job_shows_its_code_and_whether_to_retry` (only a render has links; an intake job produces no file) |
| An optional callback URL is signed with HMAC-SHA256 in `X-IncuBrix-Signature` | Met | `tests/unit/test_callbacks.py::test_the_signature_is_hmac_sha256_of_the_raw_body_in_the_documented_form`, `tests/unit/test_callbacks.py::test_a_real_receiver_can_check_the_signature_of_what_arrives`, `tests/unit/test_callbacks.py::test_a_url_intake_can_ask_for_a_callback_and_the_delivery_waits_for_the_job`, `tests/unit/test_callbacks.py::test_every_keyword_we_give_the_queue_is_one_rq_takes_or_the_job_accepts` |

Execution trace: what each route does before it answers (read from the code, not from a timing test):

| Route | What runs inline | Time bound | Result |
|---|---|---|---|
| `POST /api/v1/videos`, a file | `app/api/v1.py::post_video` reads the body and `app/jobs/intake.py::submit_upload` writes it to storage, then queues `intake_job` (probe, normalise, speech to text, transcript run in the job) | The storage write grows with the file (up to `MAX_UPLOAD_BYTES`, 512 MiB); nothing bounds it to two seconds | Work is a job; the upload write is inline |
| `POST /api/v1/videos`, a URL | `app/jobs/fetch.py::submit_url` checks the URL's shape (no network) and queues `fetch_job` | milliseconds | Job |
| `POST /api/v1/sessions/{id}/render` | `app/jobs/render.py::submit_render` checks the rows and queues `render_job` | milliseconds | Job |
| `POST /api/v1/sessions/{id}/instructions` | `app/jobs/sessions.py::run_instruction` calls the engine, which calls the language model through `GroqParser.parse` in `app/parser/llm.py`: a blocking HTTPS call, `LLM_TIMEOUT_S` (30 s) per attempt, one backoff after HTTP 429, one retry on the fallback model after a bad answer. The session row stays locked meanwhile. | Up to about two minutes in the worst case; nothing bounds it to two seconds | **Not a job** (the typed `render` instruction only starts one) |
| `POST /api/v1/sessions` | `app/jobs/sessions.py::create_session` reads the transcript row and builds the state | one database read; not measured on a long video | Inline |
| `GET /api/v1/jobs/{id}` | one job row and up to six storage `exists` calls | milliseconds | Inline |
| `GET .../timeline`, `GET .../history` | `app/jobs/sessions.py::get_timeline` replays the history on every call | proportional to words and edits; not measured on a long video | Inline |

No test measures any route's elapsed time against two seconds. A mocked timing test would not show that a slow real operation becomes a job, so none was added. The split above is pinned by `tests/unit/test_openapi_contract.py::test_the_routes_that_answer_202_are_exactly_the_ones_that_start_a_job` and `tests/unit/test_openapi_contract.py::test_every_other_v1_route_answers_inline_and_none_is_unclassified`, so a new route cannot appear unclassified.

The exact gap: the instruction route can take longer than two seconds and has no job path. Why this was not changed here: the smallest change that would satisfy the clause is not small. A job needs somewhere to store its answer (the `jobs` table cannot gain a column under ADR-0003, so a new table), an `instruction_job` in the worker with the language-model adapters, and a rule for when to answer 202 instead of 200 (a deadline cannot hand an in-flight HTTPS call to a queue, so either every instruction becomes a job or the call is repeated); and the Phase 6 runner and the hard cases expect an inline Answer. That is a design change and should be decided, not slipped in.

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
- `tests/unit/test_api_routes.py::test_the_uploaded_original_is_stored_unchanged`
- `tests/unit/test_api_routes.py::test_a_url_answers_202_and_queues_a_fetch_without_touching_the_network`
- `tests/unit/test_url_fetch.py::test_a_fetched_file_is_stored_unchanged_and_goes_through_intake`
- `tests/unit/test_url_fetch.py::test_a_name_that_resolves_inward_is_refused_before_any_connection`
- `tests/unit/test_render_job.py::test_outputs_are_stored_under_renders_job_id`
- `tests/unit/test_api_routes.py::test_a_succeeded_render_links_to_every_file_it_made`
- `tests/integration/test_render_seaweedfs.py::test_render_outputs_round_trip_through_seaweedfs`
- `tests/integration/test_storage_seaweedfs.py::test_presigned_url_serves_the_bytes`

Not proven, and caveats:
- Storage is SeaweedFS in compose; the AWS path (empty `S3_ENDPOINT_URL`) is checked by client configuration only, never run against real S3.
- An upload is held in memory while it is stored (capped at `MAX_UPLOAD_BYTES`, 512 MiB by default); streaming is a planned follow-up.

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
| Models/providers and versions used | **Not met in full** | Present: provider and model for speech to text and language model, embeddings as none with a reason, the real ffmpeg version string (`tests/unit/test_manifest_schema.py::test_the_models_say_provider_model_and_version_for_each_tool`, `tests/unit/test_render_job.py::test_manifest_has_every_required_field`). Not true to the clause: `models.stt.version` and `models.llm.version` repeat the model name; the real speech model version is in the provider's answer (`metadata.model_info`, `2024-01-06.5664` in `tests/fixtures/deepgram_sample.json`) and is discarded; and the providers and models listed come from the render worker's settings at render time, not from a record of what produced the transcript or parsed the instructions. |
| Settings | Met | `tests/unit/test_manifest_schema.py::test_a_real_render_through_the_api_has_a_valid_manifest_with_every_category`: `settings` holds the preset, video and audio encoding, music seeds and preview flag |
| Seed | Met | `settings.music_seeds` (generated music is the only randomness; `{}` when there is none): `tests/unit/test_render_job.py::test_music_seed_round_trips_into_the_manifest` |
| Timings | Met | measured per stage with an injected clock: `tests/unit/test_render_job.py::test_timings_use_the_injected_clock` |
| Cost estimate | **Partial** | Present, with currency, itemised lines, a total and a note: `tests/unit/test_render_job.py::test_cost_is_zero_for_the_mock_and_minutes_times_a_rate_for_deepgram`. Speech to text is estimated from the source minutes and a configured rate. The language-model line is `null` ("tokens per instruction are not tracked here"), so `total_usd` leaves it out and understates the cost; no language-model usage is recorded anywhere. A cost estimate that exists is not a complete one. |
| Warnings | Met | `tests/unit/test_manifest_schema.py::test_undeclared_rights_are_a_warning_in_the_manifest`, `tests/unit/test_render_job.py::test_timeline_warnings_are_carried_into_the_manifest` |
| Licence/rights information | Met | source video declared or flagged, music, and a licence for every model and tool: `tests/unit/test_manifest_schema.py::test_declared_rights_are_recorded_and_raise_no_warning`, `tests/unit/test_render_job.py::test_rights_not_declared_is_a_warning_and_declared_rights_are_not` |

Schema checks: `tests/unit/test_manifest_schema.py::test_the_schema_is_itself_a_valid_json_schema`, `tests/unit/test_manifest_schema.py::test_the_schema_rejects_a_manifest_missing_a_category`, `tests/unit/test_manifest_schema.py::test_the_manifest_of_a_render_job_run_directly_is_valid_too`.

Remaining gaps (not fixed here): record the speech provider, model and real version at intake and read them at render; record language-model provider, model and token usage per instruction and add a priced line to the estimate; decide whether intake and instruction results need a manifest.

### I10 — Batch runner
> A command-line tool that runs a folder or file of test inputs against the API and writes all results to one folder. We use this to test every submission the same way.

**Status: No**

Contract, clause by clause:

| Clause | Verdict | Evidence |
|---|---|---|
| A command-line tool | **Not met** | There is no `runner/` package: `python3 -m runner --help` answers "No module named runner" (checked 2026-10-19), `pyproject.toml` defines no console script, and `CLAUDE.md` lists `python -m runner sessions/worked_example.yaml` as the planned command. |
| ... that runs a folder or file of test inputs against the API | **Not met** | no `sessions/` folder of inputs exists either |
| ... and writes all results to one folder | **Not met** | nothing writes such a folder |

The runner is deliberately deferred to Phase 6, so I10 stays No for this assessment phase. `tests/unit/test_integration_audit.py::test_the_batch_runner_is_marked_no_and_the_audit_says_why` and `tests/unit/test_integration_audit.py::test_the_audit_cannot_say_no_runner_once_a_runner_exists` keep this honest: the second fails as soon as a `runner/` directory appears, so the point must be re-judged against the form.
