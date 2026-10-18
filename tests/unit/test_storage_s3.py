from collections.abc import Iterator
from typing import Any

import pytest
from botocore.exceptions import EndpointConnectionError
from botocore.stub import Stubber

from app.storage.base import StorageError
from app.storage.s3 import S3ObjectStore, build_client


@pytest.fixture(autouse=True)
def aws_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "env-key-id")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "env-secret")


@pytest.fixture
def stubbed() -> Iterator[tuple[S3ObjectStore, Stubber]]:
    client = build_client("http://seaweedfs:8333", "dev-key", "dev-secret")
    with Stubber(client) as stubber:
        yield S3ObjectStore(client, "bkt"), stubber


def test_ensure_bucket_creates_only_when_head_says_404(
    stubbed: tuple[S3ObjectStore, Stubber],
) -> None:
    store, stubber = stubbed
    stubber.add_client_error("head_bucket", "404", http_status_code=404)
    stubber.add_response("create_bucket", {}, {"Bucket": "bkt"})

    store.ensure_bucket()

    stubber.assert_no_pending_responses()


def test_ensure_bucket_does_nothing_when_bucket_exists(
    stubbed: tuple[S3ObjectStore, Stubber],
) -> None:
    store, stubber = stubbed
    stubber.add_response("head_bucket", {}, {"Bucket": "bkt"})

    store.ensure_bucket()

    stubber.assert_no_pending_responses()


def test_ensure_bucket_403_is_access_denied_and_never_creates(
    stubbed: tuple[S3ObjectStore, Stubber],
) -> None:
    store, stubber = stubbed
    stubber.add_client_error("head_bucket", "403", http_status_code=403)

    with pytest.raises(StorageError) as caught:
        store.ensure_bucket()

    assert caught.value.code == "STORAGE_ACCESS_DENIED"
    stubber.assert_no_pending_responses()  # a create_bucket call would have raised StubResponseError


def test_ensure_bucket_tolerates_lost_create_race(
    stubbed: tuple[S3ObjectStore, Stubber],
) -> None:
    store, stubber = stubbed
    stubber.add_client_error("head_bucket", "404", http_status_code=404)
    stubber.add_client_error("create_bucket", "BucketAlreadyOwnedByYou", http_status_code=409)

    store.ensure_bucket()


def test_exists_is_false_only_for_404(stubbed: tuple[S3ObjectStore, Stubber]) -> None:
    store, stubber = stubbed
    stubber.add_client_error("head_object", "404", http_status_code=404)
    stubber.add_client_error("head_object", "403", http_status_code=403)

    assert store.exists("k") is False
    with pytest.raises(StorageError) as caught:
        store.exists("k")
    assert caught.value.code == "STORAGE_ACCESS_DENIED"


def test_get_missing_key_is_storage_not_found(stubbed: tuple[S3ObjectStore, Stubber]) -> None:
    store, stubber = stubbed
    stubber.add_client_error("get_object", "NoSuchKey", http_status_code=404)

    with pytest.raises(StorageError) as caught:
        store.get_bytes("k")

    assert caught.value.code == "STORAGE_NOT_FOUND"


def test_unreachable_server_is_storage_unavailable() -> None:
    class Down:
        def head_object(self, **_: Any) -> None:
            raise EndpointConnectionError(endpoint_url="http://seaweedfs:8333")

    with pytest.raises(StorageError) as caught:
        S3ObjectStore(Down(), "bkt").exists("k")

    assert caught.value.code == "STORAGE_UNAVAILABLE"


def test_empty_endpoint_uses_aws_and_the_default_credential_chain() -> None:
    client = build_client("", "", "")

    assert client.meta.endpoint_url.endswith("amazonaws.com")
    # Credentials came from boto3's own chain (here the env), not from our arguments.
    assert client._request_signer._credentials.access_key == "env-key-id"


def test_custom_endpoint_uses_path_style_and_given_keys() -> None:
    client = build_client("http://seaweedfs:8333", "dev-key", "dev-secret")

    assert client.meta.endpoint_url == "http://seaweedfs:8333"
    assert client.meta.config.s3["addressing_style"] == "path"
    assert client._request_signer._credentials.access_key == "dev-key"


# --- download links (I7) --------------------------------------------------------------------


def test_links_are_signed_for_the_public_endpoint_when_one_is_configured() -> None:
    internal = build_client("http://seaweedfs:8333", "dev-key", "dev-secret")
    public = build_client("https://files.example.com", "dev-key", "dev-secret")
    store = S3ObjectStore(internal, "bkt", presign_client=public)

    url = store.url("renders/j1/output.mp4")

    assert url.startswith("https://files.example.com/bkt/renders/j1/output.mp4?")
    assert "Signature=" in url and "seaweedfs" not in url


def test_links_use_the_internal_endpoint_when_no_public_one_is_configured() -> None:
    store = S3ObjectStore(build_client("http://seaweedfs:8333", "dev-key", "dev-secret"), "bkt")

    assert store.url("renders/j1/output.mp4").startswith("http://seaweedfs:8333/bkt/renders/j1/")


def test_get_store_signs_for_s3_public_endpoint_url(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.storage import get_store

    monkeypatch.setenv("S3_ENDPOINT_URL", "http://seaweedfs:8333")
    monkeypatch.setenv("S3_ACCESS_KEY", "dev-key")
    monkeypatch.setenv("S3_SECRET_KEY", "dev-secret")
    monkeypatch.setenv("S3_BUCKET", "bkt")
    monkeypatch.setenv("S3_PUBLIC_ENDPOINT_URL", "https://files.example.com")
    get_store.cache_clear()
    try:
        assert get_store().url("k").startswith("https://files.example.com/bkt/k?")
        monkeypatch.setenv("S3_PUBLIC_ENDPOINT_URL", "")
        get_store.cache_clear()
        assert get_store().url("k").startswith("http://seaweedfs:8333/bkt/k?")
    finally:
        get_store.cache_clear()
