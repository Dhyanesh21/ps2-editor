import pytest

from app.storage.base import StorageError
from app.storage.memory import InMemoryObjectStore


def test_round_trip() -> None:
    store = InMemoryObjectStore()

    store.put_bytes("a/b", b"hello")

    assert store.get_bytes("a/b") == b"hello"


def test_exists_is_false_before_and_true_after_put() -> None:
    store = InMemoryObjectStore()

    assert store.exists("k") is False
    store.put_bytes("k", b"x")

    assert store.exists("k") is True


def test_missing_key_raises_storage_not_found() -> None:
    store = InMemoryObjectStore()

    with pytest.raises(StorageError) as caught:
        store.get_bytes("nope")

    assert caught.value.code == "STORAGE_NOT_FOUND"


def test_url_names_the_key() -> None:
    assert InMemoryObjectStore().url("sources/abc") == "memory://sources/abc"


def test_interface_has_no_delete() -> None:
    assert not hasattr(InMemoryObjectStore(), "delete")
