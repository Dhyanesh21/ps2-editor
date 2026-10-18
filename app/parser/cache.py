"""Parse cache: the same instruction in the same context never costs a second LLM call.

key = sha256(instruction + context version), where the context version is the hash of the
context's canonical JSON. Change a caption or the length and the key changes.
"""

import hashlib
import json
from typing import Any, Protocol

from sqlalchemy.orm import Session, sessionmaker

from app.db import ParseCacheRecord
from app.engine.models import ParseContext


def context_version(context: ParseContext) -> str:
    canonical = json.dumps(
        context.model_dump(mode="json"), sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def cache_key(instruction: str, context: ParseContext) -> str:
    return hashlib.sha256((instruction + context_version(context)).encode("utf-8")).hexdigest()


class ParseCache(Protocol):
    def get(self, key: str) -> dict[str, Any] | None: ...

    def set(self, key: str, value: dict[str, Any]) -> None: ...


class MemoryParseCache:
    def __init__(self) -> None:
        self._items: dict[str, dict[str, Any]] = {}

    def get(self, key: str) -> dict[str, Any] | None:
        return self._items.get(key)

    def set(self, key: str, value: dict[str, Any]) -> None:
        self._items[key] = value


class DbParseCache:
    """Postgres (or SQLite in unit tests) through the table in app/db.py."""

    def __init__(self, factory: "sessionmaker[Session]") -> None:
        self._factory = factory

    def get(self, key: str) -> dict[str, Any] | None:
        with self._factory() as session:
            record = session.get(ParseCacheRecord, key)
            return None if record is None else dict(record.result)

    def set(self, key: str, value: dict[str, Any]) -> None:
        with self._factory() as session:
            session.merge(ParseCacheRecord(key=key, result=value))  # insert or overwrite
            session.commit()
