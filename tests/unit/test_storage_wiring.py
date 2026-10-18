from collections.abc import Iterator
from typing import Annotated

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from app.api import storage_deps
from app.api.errors import ERRORS, install_handlers
from app.api.storage_deps import require_store, storage_lifespan
from app.storage.base import ObjectStore, StorageError
from app.storage.memory import InMemoryObjectStore


class FakeBucketStore(InMemoryObjectStore):
    """Fake whose ensure_bucket fails with `error` until `error` is set to None."""

    def __init__(self, error: str | None) -> None:
        super().__init__()
        self.error = error
        self.ensure_calls = 0

    def ensure_bucket(self) -> None:
        self.ensure_calls += 1
        if self.error:
            raise StorageError(self.error)


def make_client(monkeypatch: pytest.MonkeyPatch, store: FakeBucketStore) -> Iterator[TestClient]:
    monkeypatch.setattr(storage_deps, "get_store", lambda: store)
    app = FastAPI(lifespan=storage_lifespan)
    install_handlers(app)

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/needs-storage")
    def needs_storage(s: Annotated[ObjectStore, Depends(require_store)]) -> dict[str, bool]:
        return {"ok": True}

    with TestClient(app) as client:
        yield client


def test_startup_creates_bucket_once_and_serves(monkeypatch: pytest.MonkeyPatch) -> None:
    store = FakeBucketStore(error=None)

    for client in make_client(monkeypatch, store):
        assert client.get("/needs-storage").json() == {"ok": True}

    assert store.ensure_calls == 1


def test_storage_failure_at_startup_does_not_break_liveness(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = FakeBucketStore(error="STORAGE_UNAVAILABLE")

    for client in make_client(monkeypatch, store):
        assert client.get("/health").status_code == 200


def test_dependent_route_surfaces_the_storage_code_as_503(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = FakeBucketStore(error="STORAGE_ACCESS_DENIED")

    for client in make_client(monkeypatch, store):
        response = client.get("/needs-storage")

    assert response.status_code == 503
    error = response.json()["error"]
    assert (error["code"], error["retryable"]) == ("STORAGE_ACCESS_DENIED", False)
    assert error["message"] == ERRORS["STORAGE_ACCESS_DENIED"].message


def test_dependent_route_recovers_once_storage_is_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = FakeBucketStore(error="STORAGE_UNAVAILABLE")

    for client in make_client(monkeypatch, store):
        assert client.get("/needs-storage").status_code == 503
        store.error = None
        assert client.get("/needs-storage").status_code == 200
        calls = store.ensure_calls
        assert client.get("/needs-storage").status_code == 200
        assert store.ensure_calls == calls  # healthy again: no further bucket checks
