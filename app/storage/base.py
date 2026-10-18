"""Object store interface.

`put_bytes` is a primitive: it overwrites whatever is at `key` and does NOT guarantee that
arbitrary keys are immutable. Originals are write-once only because every original write goes
through `app.storage.sources.put_source`. There is deliberately no delete operation.
"""

from typing import Protocol


class StorageError(Exception):
    """A storage failure. `.code` is one of the STORAGE_* codes in the README error table."""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(f"{code}: {message}" if message else code)
        self.code = code


class ObjectStore(Protocol):
    def put_bytes(self, key: str, data: bytes) -> None: ...

    def get_bytes(self, key: str) -> bytes: ...

    def exists(self, key: str) -> bool: ...

    def url(self, key: str, expires_s: int = 3600) -> str: ...
