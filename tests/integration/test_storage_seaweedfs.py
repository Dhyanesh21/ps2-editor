import hashlib
import time
import urllib.request
import uuid
from urllib.parse import urlsplit, urlunsplit

import pytest

from app.storage.base import StorageError
from app.storage.config import StorageSettings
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


def _fetch_presigned(url: str) -> bytes:
    """Fetch a presigned link from inside the Docker network.

    The link names the public address (S3_PUBLIC_ENDPOINT_URL, localhost:8333 in .env.example), which
    is for clients outside Docker: from inside a container it is the container itself. The signature
    covers the Host header, so connect to the internal endpoint and send the public Host, which still
    checks the signature the way an outside client would.
    """
    link = urlsplit(url)
    internal = urlsplit(StorageSettings().s3_endpoint_url)
    target = urlunsplit((internal.scheme, internal.netloc, link.path, link.query, ""))
    request = urllib.request.Request(target, headers={"Host": link.netloc})
    with urllib.request.urlopen(request, timeout=10) as response:
        body: bytes = response.read()
    return body


def test_presigned_url_serves_the_bytes(s3_store: S3ObjectStore) -> None:
    key = put_source(s3_store, _unique_bytes())

    body = _fetch_presigned(s3_store.url(key, expires_s=60))

    assert body == s3_store.get_bytes(key)
