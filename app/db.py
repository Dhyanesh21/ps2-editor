"""Tables for the intake flow. Created at startup with `create_all` (ADR-0003: no Alembic yet).

Nothing here is a timeline, so ids and statuses are plain strings. Positions inside the
transcript JSON are integer milliseconds in ORIGINAL time, like everywhere else.
"""

from functools import lru_cache
from typing import Any

from pydantic_settings import BaseSettings
from sqlalchemy import JSON, Engine, ForeignKey, String, create_engine, event
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    Session,
    mapped_column,
    relationship,
    sessionmaker,
)
from sqlalchemy.pool import StaticPool

# JSONB on Postgres (indexable), plain JSON elsewhere (SQLite in unit tests).
JsonDoc = JSON().with_variant(JSONB(), "postgresql")


class Base(DeclarativeBase):
    pass


class Video(Base):
    __tablename__ = "videos"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    sha256: Mapped[str] = mapped_column(String(64), unique=True)
    duration_ms: Mapped[int | None]
    fps_num: Mapped[int | None]
    fps_den: Mapped[int | None]
    status: Mapped[str] = mapped_column(String(16), default="pending")  # pending|ready|failed


class TranscriptRecord(Base):
    __tablename__ = "transcripts"

    video_id: Mapped[str] = mapped_column(ForeignKey("videos.id"), primary_key=True)
    # Not read anywhere: it tells the unit of work to INSERT the video before its transcript.
    video: Mapped[Video] = relationship()
    # {"words": [...], "warnings": [...], "silences": [[start_ms, end_ms], ...]}
    json: Mapped[dict[str, Any]] = mapped_column(JsonDoc)


class Job(Base):
    __tablename__ = "jobs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    kind: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(16), default="queued")  # queued|running|done|failed
    progress: Mapped[int] = mapped_column(default=0)  # 0-100
    error_code: Mapped[str | None] = mapped_column(String(64))
    retryable: Mapped[bool] = mapped_column(default=False)
    video_id: Mapped[str | None] = mapped_column(ForeignKey("videos.id"))
    video: Mapped[Video | None] = relationship()  # same reason as TranscriptRecord.video


class SessionRecord(Base):
    """One editing session: a SessionState saved as JSON between instructions.

    The engine is pure, so the session is only this state. Replaying `history` on the untouched
    original gives the timeline; nothing derived is stored.
    """

    __tablename__ = "sessions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    video_id: Mapped[str] = mapped_column(ForeignKey("videos.id"))
    video: Mapped[Video] = relationship()  # same reason as TranscriptRecord.video
    state: Mapped[dict[str, Any]] = mapped_column(JsonDoc)


class IdempotencyRecord(Base):
    """One Idempotency-Key: claimed before a POST runs, completed with the answer once it succeeds.

    `scope` is the caller (app.api.auth.caller_id), so two callers can use one key.
    `expires_at` is when a claim that never finished stops blocking (lock time), or when a
    finished record stops replaying (TTL). Seconds since the epoch.
    """

    __tablename__ = "idempotency_keys"

    scope: Mapped[str] = mapped_column(String(64), primary_key=True, default="")
    key: Mapped[str] = mapped_column(String(255), primary_key=True)
    request_hash: Mapped[str] = mapped_column(String(64))
    state: Mapped[str] = mapped_column(String(16))  # in_progress|done
    status_code: Mapped[int | None]
    body: Mapped[dict[str, Any] | None] = mapped_column(JsonDoc)
    location: Mapped[str | None] = mapped_column(String(255))
    expires_at: Mapped[float] = mapped_column(index=True)


class ParseCacheRecord(Base):
    """One saved LLM parse. The key hashes the instruction and the context it was parsed in."""

    __tablename__ = "llm_parse_cache"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    result: Mapped[dict[str, Any]] = mapped_column(JsonDoc)  # a ParseResult as JSON


class JobCallback(Base):
    """Where to tell the caller that a job ended, and how that went.

    Written in the same commit as the job, so a job that ends at once cannot beat it. `state` is
    pending until the delivery job has either got a 2xx answer (delivered) or given up (failed).

    Delivery is best effort. `failed` means the caller was NOT told (or we cannot be sure they
    were), and it never changes the job above: the caller can always GET the job. A receiver may
    see a callback twice if our read of its answer timed out, so it should dedupe on `job_id`.
    """

    __tablename__ = "job_callbacks"

    job_id: Mapped[str] = mapped_column(ForeignKey("jobs.id"), primary_key=True)
    url: Mapped[str] = mapped_column(String(2048))
    state: Mapped[str] = mapped_column(String(16), default="pending")  # pending|delivered|failed
    attempts: Mapped[int] = mapped_column(default=0)
    last_status: Mapped[int | None]  # the HTTP status of the last attempt, if there was one


class JobResult(Base):
    """What a finished instruction job answered, as JSON (the Answer, plus `render_job_id`).

    A table of its own: `jobs` cannot gain a column on an existing database (ADR-0003), but
    `create_all` does create a new table.
    """

    __tablename__ = "job_results"

    job_id: Mapped[str] = mapped_column(ForeignKey("jobs.id"), primary_key=True)
    json: Mapped[dict[str, Any]] = mapped_column(JsonDoc)


class DatabaseSettings(BaseSettings):
    """Read from the environment only (DATABASE_URL)."""

    database_url: str = ""


def sqlalchemy_url(url: str) -> str:
    """`postgresql://` would select psycopg2; the installed driver is psycopg 3."""
    if url.startswith("postgresql://"):
        return "postgresql+psycopg://" + url.removeprefix("postgresql://")
    return url


def make_engine(url: str) -> Engine:
    url = sqlalchemy_url(url)
    if url.startswith("sqlite"):
        if url == "sqlite://":  # in-memory: every session must share the one connection
            engine = create_engine(
                url, poolclass=StaticPool, connect_args={"check_same_thread": False}
            )
        else:
            engine = create_engine(url)
        # SQLite ignores foreign keys unless asked; Postgres never does. Match Postgres.
        event.listen(engine, "connect", lambda conn, _: conn.execute("PRAGMA foreign_keys=ON"))
        return engine
    return create_engine(url, pool_pre_ping=True)


def init_db(engine: Engine) -> None:
    Base.metadata.create_all(engine)  # idempotent: existing tables are left alone


@lru_cache
def get_session_factory() -> "sessionmaker[Session]":
    url = DatabaseSettings().database_url
    if not url:
        raise ValueError("DATABASE_URL is not set")
    engine = make_engine(url)
    init_db(engine)
    return sessionmaker(engine, expire_on_commit=False)
