"""Idempotency claims on a real Postgres: only one of many simultaneous requests may win.

SQLite in the unit tests cannot show this. The guarantee is the primary key on (scope, key), so
it has to be seen with separate connections racing, the way several API processes would.
"""

import os
import threading
import uuid
from collections.abc import Iterator

import pytest
from fastapi.responses import JSONResponse
from sqlalchemy import Engine, delete, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from app.api import idempotency
from app.api.settings import ApiSettings
from app.db import DatabaseSettings, IdempotencyRecord, init_db, make_engine

pytestmark = pytest.mark.integration


def _unavailable(reason: str) -> None:
    if os.environ.get("REQUIRE_INTEGRATION") == "1":
        pytest.fail(f"integration test required but the database is unavailable: {reason}")
    pytest.skip(f"database unavailable: {reason}")


@pytest.fixture(scope="module")
def pg_engine() -> Iterator[Engine]:
    url = DatabaseSettings().database_url
    if not url.startswith("postgresql"):
        _unavailable("DATABASE_URL is not a postgresql:// URL")
    engine = make_engine(url)
    try:
        with engine.connect() as conn:
            conn.execute(text("select 1"))
    except OperationalError as error:
        _unavailable(type(error).__name__)
    init_db(engine)
    yield engine
    engine.dispose()


@pytest.fixture
def key(pg_engine: Engine) -> Iterator[str]:
    value = f"race-{uuid.uuid4()}"
    yield value
    with Session(pg_engine) as session:
        session.execute(delete(IdempotencyRecord).where(IdempotencyRecord.key == value))
        session.commit()


def test_twelve_simultaneous_requests_with_one_key_let_exactly_one_through(
    pg_engine: Engine, key: str
) -> None:
    sessions = sessionmaker(pg_engine, expire_on_commit=False)
    start = threading.Barrier(12)
    kinds: list[str] = []

    def attempt() -> None:
        with sessions() as db:
            start.wait()  # all twelve claim at the same moment
            kinds.append(idempotency.claim(db, "", key, "h" * 64, ApiSettings()).kind)

    threads = [threading.Thread(target=attempt) for _ in range(12)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert sorted(kinds) == ["claimed"] + ["in_progress"] * 11


def test_a_finished_answer_is_stored_as_json_and_replayed(pg_engine: Engine, key: str) -> None:
    sessions = sessionmaker(pg_engine, expire_on_commit=False)
    answer = JSONResponse(
        {"job_id": "j-1", "status": "queued"}, 202, {"Location": "/api/v1/jobs/j-1"}
    )
    with sessions() as db:
        assert idempotency.claim(db, "", key, "a" * 64, ApiSettings()).kind == "claimed"
        idempotency.finish(db, "", key, "a" * 64, answer, ApiSettings())

    with sessions() as db:
        again = idempotency.claim(db, "", key, "a" * 64, ApiSettings())
        other = idempotency.claim(db, "", key, "b" * 64, ApiSettings())

    assert again.kind == "replay" and again.record is not None
    assert again.record.body == {"job_id": "j-1", "status": "queued"}
    assert (again.record.status_code, again.record.location) == (202, "/api/v1/jobs/j-1")
    assert other.kind == "reused"
