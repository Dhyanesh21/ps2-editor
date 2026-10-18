import hashlib

from app.storage.memory import InMemoryObjectStore
from app.storage.sources import put_source, source_key


def test_key_is_sources_slash_sha256_of_the_bytes() -> None:
    data = b"original upload"
    store = InMemoryObjectStore()

    key = put_source(store, data)

    assert key == "sources/" + hashlib.sha256(data).hexdigest()
    assert key == source_key(hashlib.sha256(data).hexdigest())


def test_original_bytes_are_stored_unchanged() -> None:
    data = bytes(range(256)) * 4
    store = InMemoryObjectStore()

    key = put_source(store, data)

    assert store.get_bytes(key) == data


def test_same_bytes_twice_is_a_noop() -> None:
    store = InMemoryObjectStore()

    first = put_source(store, b"same")
    second = put_source(store, b"same")

    assert first == second
    assert store.put_count == 1


def test_different_bytes_get_different_keys() -> None:
    store = InMemoryObjectStore()

    a = put_source(store, b"one")
    b = put_source(store, b"two")

    assert a != b
    assert store.put_count == 2
    assert store.get_bytes(a) == b"one"
    assert store.get_bytes(b) == b"two"
