"""The tables on a real Postgres (the compose `postgres` service)."""

import os
from collections.abc import Iterator

import pytest
from sqlalchemy import Engine, delete, text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from app.db import DatabaseSettings, TranscriptRecord, Video, init_db, make_engine

pytestmark = pytest.mark.integration

SHA = "ab" * 32


def _unavailable(reason: str) -> None:
    # Same policy as the storage tests: `make test` sets REQUIRE_INTEGRATION=1, so a missing
    # Postgres fails there instead of passing on a silent skip.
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
def clean(pg_engine: Engine) -> Iterator[Engine]:
    def wipe() -> None:
        with Session(pg_engine) as session:
            session.execute(delete(TranscriptRecord).where(TranscriptRecord.video_id == "v_test"))
            session.execute(delete(Video).where(Video.sha256 == SHA))
            session.commit()

    wipe()
    yield pg_engine
    wipe()


def test_creating_the_tables_twice_is_harmless(pg_engine: Engine) -> None:
    init_db(pg_engine)
    init_db(pg_engine)


def test_a_second_video_with_the_same_hash_is_refused_by_the_database(clean: Engine) -> None:
    with Session(clean) as session:
        session.add(Video(id="v_test", sha256=SHA, status="pending"))
        session.commit()
        session.add(Video(id="v_test2", sha256=SHA, status="pending"))
        with pytest.raises(IntegrityError):
            session.commit()


def test_the_transcript_document_round_trips_as_json(clean: Engine) -> None:
    doc = {"words": [{"id": "w_0001", "text": "hé"}], "warnings": [], "silences": [[100, 400]]}
    with Session(clean) as session:
        session.add(Video(id="v_test", sha256=SHA, status="ready"))
        session.add(TranscriptRecord(video_id="v_test", json=doc))
        session.commit()
    with Session(clean) as session:
        record = session.get(TranscriptRecord, "v_test")
        assert record is not None
        assert record.json == doc
