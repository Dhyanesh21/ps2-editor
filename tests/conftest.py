"""Settings every test shares."""

from collections.abc import Iterator
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def upload_spool(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Path]:
    """Each test gets its own UPLOAD_SPOOL_DIR, where uploads wait for their intake job (I3)."""
    spool = tmp_path_factory.mktemp("spool")
    monkeypatch.setenv("UPLOAD_SPOOL_DIR", str(spool))
    yield spool


@pytest.fixture(autouse=True)
def mock_embedder(monkeypatch: pytest.MonkeyPatch) -> None:
    """The image bakes in the real model (ADR-0011); tests use the mock unless they ask."""
    monkeypatch.setenv("EMBEDDER", "mock")


@pytest.fixture(autouse=True)
def default_llm_models(monkeypatch: pytest.MonkeyPatch) -> None:
    """`make test` runs in the api container, which gets .env: a model chosen there (say 20b while
    120b's daily quota is spent) must not change what the tests see. Tests that need one set it."""
    monkeypatch.delenv("LLM_MODEL", raising=False)
    monkeypatch.delenv("LLM_FALLBACK_MODEL", raising=False)
