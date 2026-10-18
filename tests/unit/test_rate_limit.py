"""Rate limiting (I3): a fixed window per caller, counted in Redis.

The counter is one key per caller per window: `INCR` it, and set it to expire when the window
ends. These tests use a dict-backed Redis and a clock they move by hand, so no test waits.
"""

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.api import deps, ratelimit
from app.api.auth import caller_id
from app.api.errors import ERRORS
from app.api.main import app
from app.api.settings import ApiSettings
from tests.fixtures.api import TOKEN
from tests.unit.test_api_routes import V1, Api, api, error_of  # noqa: F401 - the fixture
from tests.unit.test_logging import Lines, lines  # noqa: F401 - the fixture, reused as is

LIMIT = 3
WINDOW = 60


@pytest.fixture
def limited(api: Api, monkeypatch: pytest.MonkeyPatch) -> Api:
    """The api fixture with a limit of 3 per 60 s and the clock stopped at t=100."""
    app.dependency_overrides[deps.get_api_settings] = lambda: ApiSettings(
        api_token=SecretStr(TOKEN), rate_limit_requests=LIMIT, rate_limit_window_s=WINDOW
    )
    monkeypatch.setattr(ratelimit, "clock", lambda: 100.0)
    return api


def get(api: Api, headers: dict[str, str] | None = None) -> int:
    return api.client.get(f"{V1}/jobs/none", headers=headers).status_code


def test_requests_up_to_the_limit_get_through(limited: Api) -> None:
    assert [get(limited) for _ in range(LIMIT)] == [404] * LIMIT  # 404: past the guard


def test_the_request_over_the_limit_is_a_429_with_retry_after(limited: Api) -> None:
    for _ in range(LIMIT):
        get(limited)

    response = limited.client.get(f"{V1}/jobs/none")

    error = error_of(response)
    assert response.status_code == 429 and error["code"] == "RATE_LIMITED"
    assert error["retryable"] is True
    assert response.headers["Retry-After"] == "20"  # t=100 in the window 60..120
    assert error["details"] == {"limit": LIMIT, "window_s": WINDOW, "retry_after_s": 20}
    assert response.headers["X-Correlation-Id"]


def test_the_limit_is_a_registry_entry_as_a_retryable_429() -> None:
    assert ERRORS["RATE_LIMITED"].status == 429 and ERRORS["RATE_LIMITED"].retryable is True


def test_a_new_window_starts_a_new_count(limited: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    for _ in range(LIMIT + 1):
        get(limited)
    monkeypatch.setattr(ratelimit, "clock", lambda: 120.0)  # the next window begins

    assert get(limited) == 404


def test_the_retry_after_never_reaches_zero(limited: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ratelimit, "clock", lambda: 119.9)
    for _ in range(LIMIT):
        get(limited)

    response = limited.client.get(f"{V1}/jobs/none")

    assert response.status_code == 429 and int(response.headers["Retry-After"]) >= 1


def test_the_counter_is_one_key_per_caller_and_window_and_expires_with_the_window(
    limited: Api,
) -> None:
    get(limited)

    [key] = limited.redis.counts
    assert key == f"rl:{caller_id(TOKEN)}:1"  # 100 // 60
    assert TOKEN not in key
    assert limited.redis.expiries[key] == WINDOW


def test_another_caller_has_a_count_of_their_own(limited: Api) -> None:
    for _ in range(LIMIT + 1):
        get(limited)
    app.dependency_overrides[deps.get_api_settings] = lambda: ApiSettings(
        api_token=SecretStr("second-token"), rate_limit_requests=LIMIT, rate_limit_window_s=WINDOW
    )

    status = get(limited, {"Authorization": "Bearer second-token"})

    assert status == 404


def test_a_refused_token_does_not_use_up_the_limit(limited: Api) -> None:
    other = TestClient(app)
    for _ in range(LIMIT + 2):
        other.get(f"{V1}/jobs/none", headers={"Authorization": "Bearer nope"})

    assert [get(limited) for _ in range(LIMIT)] == [404] * LIMIT


def test_the_health_check_is_never_limited(limited: Api) -> None:
    for _ in range(LIMIT + 5):
        assert limited.client.get("/health").status_code == 200


def test_posts_count_too(limited: Api) -> None:
    for _ in range(LIMIT):
        limited.client.post(f"{V1}/sessions", json={"video_id": "nope"})

    response = limited.client.post(f"{V1}/sessions", json={"video_id": "nope"})

    assert response.status_code == 429


def test_when_redis_is_down_requests_still_go_through_and_the_operator_is_told(
    limited: Api, lines: Lines
) -> None:
    limited.redis.down = True

    statuses = [get(limited) for _ in range(LIMIT + 2)]

    assert statuses == [404] * (LIMIT + 2)  # open: a Redis outage must not take the API down
    warnings = [line for line in lines.all() if line["level"] == "WARNING"]
    assert any("rate limit" in line["message"].lower() for line in warnings)
    assert TOKEN not in lines.text()


def test_the_defaults_are_generous_enough_for_a_normal_session() -> None:
    settings = ApiSettings()

    assert settings.rate_limit_requests >= 60 and settings.rate_limit_window_s == 60
