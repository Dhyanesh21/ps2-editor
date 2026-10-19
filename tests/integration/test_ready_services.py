"""GET /ready against the real Postgres, Redis and SeaweedFS (I8).

The unit tests fake the three checks; this is the one place they run for real. With everything up
it is 200. Pointed at a Redis that is not there it is a 503 that names Redis and only Redis, which
is what lets an orchestrator tell "wait" from "broken".
"""

import os
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from app.api import deps
from app.api.main import app
from app.db import DatabaseSettings
from app.storage.config import StorageSettings

pytestmark = pytest.mark.integration


def _unavailable(reason: str) -> None:
    if os.environ.get("REQUIRE_INTEGRATION") == "1":
        pytest.fail(f"integration test required but a service is not configured: {reason}")
    pytest.skip(f"not configured: {reason}")


@pytest.fixture
def real_services() -> Iterator[None]:
    if not DatabaseSettings().database_url.startswith("postgresql"):
        _unavailable("DATABASE_URL is not a postgresql:// URL")
    if not StorageSettings().s3_endpoint_url or not os.environ.get("REDIS_URL"):
        _unavailable("S3_ENDPOINT_URL or REDIS_URL is not set")
    app.dependency_overrides.clear()  # nothing faked
    deps.get_ready_redis.cache_clear()
    deps.get_api_settings.cache_clear()
    yield
    deps.get_ready_redis.cache_clear()
    deps.get_api_settings.cache_clear()


@pytest.mark.usefixtures("real_services")
def test_ready_is_200_when_postgres_redis_and_storage_all_answer() -> None:
    response = TestClient(app).get("/ready")

    assert response.status_code == 200, response.text
    assert response.json() == {
        "status": "ready",
        "checks": {"database": "ok", "redis": "ok", "storage": "ok"},
    }


@pytest.mark.usefixtures("real_services")
def test_ready_names_redis_alone_when_redis_is_unreachable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("REDIS_URL", "redis://127.0.0.1:1/0")  # nothing listens on port 1
    monkeypatch.setenv("READY_TIMEOUT_S", "1")
    deps.get_ready_redis.cache_clear()
    deps.get_api_settings.cache_clear()

    response = TestClient(app).get("/ready")

    assert response.status_code == 503
    error = response.json()["error"]
    assert error["code"] == "NOT_READY" and error["retryable"] is True
    assert error["details"]["checks"] == {"database": "ok", "redis": "failed", "storage": "ok"}
    assert "127.0.0.1" not in response.text  # where it tried is not part of the answer
