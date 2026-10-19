"""Idempotency-Key on every POST (I4): the same request with the same key never does the work twice.

A key is claimed (in Postgres, by its primary key) before the route runs, so two requests
cannot both pass. Only a success is kept; a failure releases the key so the caller can fix the
request and send it again.
"""

import json
from pathlib import Path
from typing import Any

import pytest

from app.api import idempotency
from app.api.auth import caller_id
from app.api.settings import ApiSettings
from app.db import IdempotencyRecord, Job
from tests.fixtures.api import TOKEN
from tests.unit.test_api_routes import (  # noqa: F401
    V1,
    VIDEO_BYTES,
    Api,
    api,
    error_of,
    ready_video,
    start_session,
)

KEY = {"Idempotency-Key": "order-2024-001"}


def keys(api: Api) -> list[IdempotencyRecord]:
    with api.sessions() as db:
        return list(db.query(IdempotencyRecord))


def jobs(api: Api) -> int:
    with api.sessions() as db:
        return db.query(Job).count()


def render(api: Api, session_id: str, headers: dict[str, str] | None = None, **body: Any) -> Any:
    return api.client.post(f"{V1}/sessions/{session_id}/render", json=body or None, headers=headers)


# --- replay ---------------------------------------------------------------------------------


def test_the_same_key_and_request_replays_the_first_answer_and_queues_once(api: Api) -> None:
    session_id = start_session(api)

    first = render(api, session_id, KEY, preset="social")
    second = render(api, session_id, KEY, preset="social")

    assert first.status_code == second.status_code == 202
    assert second.json() == first.json()
    assert second.headers["location"] == first.headers["location"]
    assert len(api.queue.calls) == 1 and jobs(api) == 1


def test_a_replay_says_so_and_the_first_answer_does_not(api: Api) -> None:
    session_id = start_session(api)

    first = render(api, session_id, KEY)
    second = render(api, session_id, KEY)

    assert "idempotent-replayed" not in first.headers
    assert second.headers["idempotent-replayed"] == "true"


def test_without_a_key_every_post_is_new(api: Api) -> None:
    session_id = start_session(api)

    ids = {render(api, session_id).json()["job_id"] for _ in range(2)}

    assert len(ids) == 2 and len(api.queue.calls) == 2 and keys(api) == []


def test_two_different_keys_are_two_requests(api: Api) -> None:
    session_id = start_session(api)

    render(api, session_id, {"Idempotency-Key": "a-1"})
    render(api, session_id, {"Idempotency-Key": "b-1"})

    assert len(api.queue.calls) == 2


def test_a_repeated_upload_with_one_key_is_stored_and_queued_once(api: Api) -> None:
    def send() -> Any:
        return api.client.post(f"{V1}/videos", files={"file": ("a.mp4", VIDEO_BYTES)}, headers=KEY)

    first, second = send(), send()

    assert first.status_code == 202 and second.json() == first.json()
    assert len(api.queue.calls) == 1


def test_a_replayed_upload_leaves_only_the_first_upload_s_file_in_the_spool(
    api: Api, upload_spool: Path
) -> None:
    """The replay never reaches the route, so its own spooled copy must be removed (ADR-0010)."""
    import hashlib

    for _ in range(3):
        api.client.post(f"{V1}/videos", files={"file": ("a.mp4", VIDEO_BYTES)}, headers=KEY)

    assert [p.name for p in upload_spool.iterdir()] == [hashlib.sha256(VIDEO_BYTES).hexdigest()]


def test_a_repeated_session_start_with_one_key_makes_one_session(api: Api) -> None:
    video_id = ready_video(api)

    first = api.client.post(f"{V1}/sessions", json={"video_id": video_id}, headers=KEY)
    second = api.client.post(f"{V1}/sessions", json={"video_id": video_id}, headers=KEY)

    assert first.status_code == second.status_code == 201
    assert second.json() == first.json()


def test_a_repeated_typed_render_queues_one_render_and_applies_one_instruction(api: Api) -> None:
    session_id = start_session(api)
    url = f"{V1}/sessions/{session_id}/instructions"

    first = api.client.post(url, json={"instruction": "render"}, headers=KEY)
    second = api.client.post(url, json={"instruction": "render"}, headers=KEY)

    assert first.status_code == 200 and first.json()["render_job_id"]
    assert second.json() == first.json()
    assert second.headers["location"] == first.headers["location"]
    assert [call[0].__name__ for call in api.queue.calls] == ["render_job"]
    history = api.client.get(f"{V1}/sessions/{session_id}/history").json()
    assert len(history["groups"]) <= 1  # a render adds no edit, and a replay adds nothing


def test_a_get_with_a_key_is_just_a_get(api: Api) -> None:
    api.client.get(f"{V1}/jobs/nope", headers=KEY)

    assert keys(api) == []


# --- the same key, a different request ------------------------------------------------------


def test_the_same_key_with_another_body_is_refused(api: Api) -> None:
    session_id = start_session(api)
    render(api, session_id, KEY, preset="social")

    response = render(api, session_id, KEY, preset="podcast")

    assert response.status_code == 422
    assert error_of(response)["code"] == "IDEMPOTENCY_KEY_REUSED"
    assert error_of(response)["retryable"] is False
    assert len(api.queue.calls) == 1


def test_the_same_key_on_another_path_is_refused(api: Api) -> None:
    video_id = ready_video(api)
    first, second = (
        api.client.post(f"{V1}/sessions", json={"video_id": video_id}).json()["session_id"]
        for _ in range(2)
    )
    render(api, first, KEY)

    response = render(api, second, KEY)

    assert error_of(response)["code"] == "IDEMPOTENCY_KEY_REUSED"


def test_the_same_key_with_another_file_is_refused(api: Api) -> None:
    api.client.post(f"{V1}/videos", files={"file": ("a.mp4", VIDEO_BYTES)}, headers=KEY)

    response = api.client.post(
        f"{V1}/videos", files={"file": ("a.mp4", VIDEO_BYTES + b"!")}, headers=KEY
    )

    assert error_of(response)["code"] == "IDEMPOTENCY_KEY_REUSED"


# --- two at once ----------------------------------------------------------------------------


def test_a_duplicate_while_the_first_is_running_is_a_retryable_conflict(api: Api) -> None:
    session_id = start_session(api)
    path = f"/sessions/{session_id}/render"
    request_hash = idempotency.request_hash("POST", f"{V1}{path}", b"")
    with api.sessions() as db:
        assert idempotency.claim(
            db, caller_id(TOKEN), KEY["Idempotency-Key"], request_hash, ApiSettings()
        )

    response = render(api, session_id, KEY)

    assert response.status_code == 409
    assert error_of(response)["code"] == "IDEMPOTENCY_IN_PROGRESS"
    assert error_of(response)["retryable"] is True
    assert api.queue.calls == []


def test_claiming_a_key_twice_lets_only_the_first_through(api: Api) -> None:
    with api.sessions() as db:
        first = idempotency.claim(db, "", "k-1", "h" * 64, ApiSettings())
        second = idempotency.claim(db, "", "k-1", "h" * 64, ApiSettings())

    assert first is not None and second is not None
    assert (first.kind, second.kind) == ("claimed", "in_progress")


def test_a_claim_that_was_never_finished_stops_blocking_after_the_lock_time(
    api: Api,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [1_000.0]
    monkeypatch.setattr(idempotency, "clock", lambda: now[0])
    settings = ApiSettings(idempotency_lock_s=60)
    with api.sessions() as db:
        idempotency.claim(db, "", "k-2", "h" * 64, settings)  # the worker died here
        now[0] += 30
        assert idempotency.claim(db, "", "k-2", "h" * 64, settings).kind == "in_progress"
        now[0] += 31
        assert idempotency.claim(db, "", "k-2", "h" * 64, settings).kind == "claimed"


# --- a failure does not keep the key --------------------------------------------------------


def test_a_failed_request_releases_the_key_so_the_fixed_request_can_run(api: Api) -> None:
    video_id = ready_video(api)
    from app.db import Video

    with api.sessions() as db:
        row = db.get(Video, video_id)
        assert row is not None
        row.status = "pending"
        db.commit()
    body = {"video_id": video_id}

    failed = api.client.post(f"{V1}/sessions", json=body, headers=KEY)
    assert error_of(failed)["code"] == "VIDEO_NOT_READY" and keys(api) == []
    with api.sessions() as db:
        row = db.get(Video, video_id)
        assert row is not None
        row.status = "ready"
        db.commit()
    retried = api.client.post(f"{V1}/sessions", json=body, headers=KEY)

    assert retried.status_code == 201
    assert [record.state for record in keys(api)] == ["done"]


def test_a_request_the_server_could_not_finish_releases_the_key(
    api: Api,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session_id = start_session(api)

    def explode(*_: Any, **__: Any) -> None:
        raise RuntimeError("down")

    monkeypatch.setattr("app.api.v1.submit_render", explode)
    response = render(api, session_id, KEY)

    assert response.status_code == 500 and keys(api) == []


# --- the stored record ----------------------------------------------------------------------


def test_the_record_keeps_the_answer_and_a_hash_not_the_body(api: Api) -> None:
    session_id = start_session(api)
    answer = render(api, session_id, KEY, source_licence="private licence text")

    [record] = keys(api)
    assert (record.scope, record.key, record.state) == (
        caller_id(TOKEN),
        KEY["Idempotency-Key"],
        "done",
    )
    assert record.status_code == 202 and record.body == answer.json()
    assert len(record.request_hash) == 64
    assert "private licence text" not in json.dumps([record.request_hash, record.body])


def test_the_record_expires_after_the_ttl_and_the_key_can_be_used_again(
    api: Api,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [1_000.0]
    monkeypatch.setattr(idempotency, "clock", lambda: now[0])
    session_id = start_session(api)
    ttl = ApiSettings().idempotency_ttl_s

    render(api, session_id, KEY)
    now[0] += ttl - 1
    assert render(api, session_id, KEY).headers["idempotent-replayed"] == "true"
    now[0] += 2
    again = render(api, session_id, KEY)

    assert "idempotent-replayed" not in again.headers and len(api.queue.calls) == 2


def test_the_ttl_and_lock_time_come_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("IDEMPOTENCY_TTL_S", "90")
    monkeypatch.setenv("IDEMPOTENCY_LOCK_S", "15")

    settings = ApiSettings()

    assert (settings.idempotency_ttl_s, settings.idempotency_lock_s) == (90, 15)


# --- what a key may look like ---------------------------------------------------------------


@pytest.mark.parametrize("key", ["", " ", "k" * 256, "has space", "tab\tkey", 'quo"te'])
def test_a_key_that_is_empty_too_long_or_not_plain_is_a_validation_error(
    api: Api,
    key: str,
) -> None:
    session_id = start_session(api)

    response = render(api, session_id, {"Idempotency-Key": key})

    assert response.status_code == 422
    assert error_of(response)["code"] == "VALIDATION_FAILED"
    assert api.queue.calls == []


@pytest.mark.parametrize(
    "key", ["a", "order-2024-001", "550e8400-e29b-41d4-a716-446655440000", "k" * 255]
)
def test_ordinary_keys_and_uuids_are_accepted(api: Api, key: str) -> None:
    session_id = start_session(api)

    assert render(api, session_id, {"Idempotency-Key": key}).status_code == 202
