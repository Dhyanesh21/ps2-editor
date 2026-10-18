from app.storage.base import StorageError


class InMemoryObjectStore:
    """Fake store for tests. `put_count` lets a test prove that a repeated write was skipped."""

    def __init__(self) -> None:
        self._objects: dict[str, bytes] = {}
        self.put_count = 0

    def put_bytes(self, key: str, data: bytes) -> None:
        self._objects[key] = data
        self.put_count += 1

    def get_bytes(self, key: str) -> bytes:
        try:
            return self._objects[key]
        except KeyError:
            raise StorageError("STORAGE_NOT_FOUND", key) from None

    def exists(self, key: str) -> bool:
        return key in self._objects

    def url(self, key: str, expires_s: int = 3600) -> str:
        return f"memory://{key}"
