import hashlib
import time
import urllib.request
import uuid

import pytest

from app.storage.base import StorageError
from app.storage.s3 import S3ObjectStore
from app.storage.sources import put_source

pytestmark = pytest.mark.integration


def _unique_bytes() -> bytes:
    return f"integration-{uuid.uuid4()}".encode()


def test_ensure_bucket_is_idempotent(s3_store: S3ObjectStore) -> None:
    s3_store.ensure_bucket()
    s3_store.ensure_bucket()


def test_put_get_exists_round_trip(s3_store: S3ObjectStore) -> None:
    key = f"tests/{uuid.uuid4()}"
    data = _unique_bytes()

    assert s3_store.exists(key) is False
    s3_store.put_bytes(key, data)

    assert s3_store.exists(key) is True
    assert s3_store.get_bytes(key) == data


def test_missing_key_is_storage_not_found(s3_store: S3ObjectStore) -> None:
    with pytest.raises(StorageError) as caught:
        s3_store.get_bytes(f"tests/{uuid.uuid4()}")

    assert caught.value.code == "STORAGE_NOT_FOUND"


def test_put_source_dedupes_and_leaves_the_object_untouched(s3_store: S3ObjectStore) -> None:
    data = _unique_bytes()

    key = put_source(s3_store, data)
    first = s3_store._client.head_object(Bucket=s3_store._bucket, Key=key)
    time.sleep(1.1)  # LastModified has one-second resolution
    again = put_source(s3_store, data)
    second = s3_store._client.head_object(Bucket=s3_store._bucket, Key=key)

    assert key == again == "sources/" + hashlib.sha256(data).hexdigest()
    assert second["LastModified"] == first["LastModified"]
    assert s3_store.get_bytes(key) == data


def test_presigned_url_serves_the_bytes(s3_store: S3ObjectStore) -> None:
    key = put_source(s3_store, _unique_bytes())

    with urllib.request.urlopen(s3_store.url(key, expires_s=60), timeout=10) as response:
        body = response.read()

    assert body == s3_store.get_bytes(key)
