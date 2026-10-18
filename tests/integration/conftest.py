import os

import pytest

from app.storage import get_store
from app.storage.base import StorageError
from app.storage.config import StorageSettings
from app.storage.s3 import S3ObjectStore


def _unavailable(reason: str) -> None:
    # `make test` sets REQUIRE_INTEGRATION=1, so a missing SeaweedFS fails there instead of
    # passing on a silent skip. Without it (CI, bare pytest) the skip is explicit.
    if os.environ.get("REQUIRE_INTEGRATION") == "1":
        pytest.fail(f"integration test required but storage is unavailable: {reason}")
    pytest.skip(f"storage unavailable: {reason}")


@pytest.fixture(scope="session")
def s3_store() -> S3ObjectStore:
    settings = StorageSettings()
    if not settings.s3_endpoint_url:
        _unavailable("S3_ENDPOINT_URL is not set")
    store = get_store()
    try:
        store.ensure_bucket()
    except StorageError as error:
        if error.code == "STORAGE_UNAVAILABLE":
            _unavailable(str(error))
        raise  # e.g. STORAGE_ACCESS_DENIED is a real misconfiguration, never a skip
    return store
