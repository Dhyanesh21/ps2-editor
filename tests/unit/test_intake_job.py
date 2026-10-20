"""The intake job, run as a plain function with an in-memory store, SQLite and the mock STT."""

import hashlib
import io
import json
import logging
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from rq.timeouts import JobTimeoutException
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.db import Job, TranscriptRecord, Video, init_db, make_engine
from app.jobs.intake import run_intake, spool_upload, submit_upload
from app.media.config import MediaSettings
from app.media.errors import MediaError
from app.media.stt import MockSTT
from app.media.transcript import Transcript
from app.storage.memory import InMemoryObjectStore
from app.storage.sources import source_key

FIXTURE = Path(__file__).parents[1] / "fixtures" / "deepgram_sample.json"


class FakeQueue:
    def __init__(self) -> None:
        self.calls: list[tuple[Callable[..., Any], tuple[Any, ...], dict[str, Any]]] = []

    def enqueue(self, func: Callable[..., Any], *args: Any, **kwargs: Any) -> None:
        self.calls.append((func, args, kwargs))


@pytest.fixture
def engine() -> Engine:
    # One shared in-memory database, with foreign keys enforced like Postgres does.
    engine = make_engine("sqlite://")
    init_db(engine)
    return engine


@pytest.fixture
def sessions(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(engine, expire_on_commit=False)


@pytest.fixture
def db(sessions: sessionmaker[Session]) -> Iterator[Session]:
    with sessions() as session:
        yield session


@pytest.fixture
def store() -> InMemoryObjectStore:
    return InMemoryObjectStore()


@pytest.fixture
def queue() -> FakeQueue:
    return FakeQueue()


@pytest.fixture
def upload(av_clip: Path) -> bytes:
    return av_clip.read_bytes()


def run(
    job_id: str,
    sessions: sessionmaker[Session],
    store: InMemoryObjectStore,
    work_dir: Path,
    stt: Any = None,
) -> None:
    run_intake(
        job_id,
        session_factory=sessions,
        store=store,
        stt=stt or MockSTT(FIXTURE),
        work_dir=work_dir,
    )


def load(sessions: sessionmaker[Session], model: type[Any], key: str) -> Any:
    with sessions() as session:
        return session.get(model, key)


# --- the happy path -------------------------------------------------------------------------


def test_a_good_upload_ends_ready_with_transcript_and_silence_map(
    db: Session,
    sessions: sessionmaker[Session],
    store: InMemoryObjectStore,
    queue: FakeQueue,
    upload: bytes,
    tmp_path: Path,
) -> None:
    video_id, job_id = submit_upload(db, upload, queue)

    run(job_id, sessions, store, tmp_path)

    job = load(sessions, Job, job_id)
    assert (job.status, job.progress, job.error_code, job.retryable) == ("done", 100, None, False)
    video = load(sessions, Video, video_id)
    assert video.status == "ready"
    assert video.sha256 == hashlib.sha256(upload).hexdigest()
    assert (video.fps_num, video.fps_den) == (30000, 1001)
    assert video.duration_ms > 0
    record = load(sessions, TranscriptRecord, video_id)
    expected = MockSTT(FIXTURE).transcribe(tmp_path / "unused.wav")
    assert record.json["words"] == json.loads(expected.canonical_json())
    assert record.json["silences"], "the tone-silence-tone clip must have a silence"
    assert all(len(span) == 2 and span[0] < span[1] for span in record.json["silences"])


def test_the_transcript_record_keeps_the_probe_facts_a_session_needs(
    db: Session,
    sessions: sessionmaker[Session],
    store: InMemoryObjectStore,
    queue: FakeQueue,
    upload: bytes,
    av_clip: Path,
    tmp_path: Path,
) -> None:
    from app.media.probe import probe

    video_id, job_id = submit_upload(db, upload, queue)

    run(job_id, sessions, store, tmp_path)

    found = probe(av_clip)
    record = load(sessions, TranscriptRecord, video_id)
    assert record.json["probe"] == {
        "width": found.width,
        "height": found.height,
        "has_audio": True,
    }


def test_the_original_is_stored_unchanged_under_its_hash(
    db: Session,
    sessions: sessionmaker[Session],
    store: InMemoryObjectStore,
    queue: FakeQueue,
    upload: bytes,
    tmp_path: Path,
) -> None:
    _, job_id = submit_upload(db, upload, queue)
    run(job_id, sessions, store, tmp_path)

    assert store.get_bytes(source_key(hashlib.sha256(upload).hexdigest())) == upload
    assert store.put_count == 1


def test_submit_enqueues_the_job_after_the_rows_exist(
    db: Session, store: InMemoryObjectStore, queue: FakeQueue, upload: bytes
) -> None:
    _, job_id = submit_upload(db, upload, queue)

    assert len(queue.calls) == 1
    assert queue.calls[0][1] == (job_id,)
    job = db.get(Job, job_id)
    assert job is not None
    assert (job.kind, job.status, job.progress) == ("intake", "queued", 0)


def test_the_job_reports_progress_while_the_stages_run(
    db: Session,
    sessions: sessionmaker[Session],
    store: InMemoryObjectStore,
    queue: FakeQueue,
    upload: bytes,
    tmp_path: Path,
) -> None:
    _, job_id = submit_upload(db, upload, queue)
    seen: list[tuple[str, int]] = []

    class Spy:
        def transcribe(self, wav_path: Path) -> Transcript:
            job = load(sessions, Job, job_id)  # a second session sees only committed progress
            seen.append((job.status, job.progress))
            return MockSTT(FIXTURE).transcribe(wav_path)

    run(job_id, sessions, store, tmp_path, stt=Spy())

    assert seen == [("running", 30)]  # media is probed and normalised before speech to text


def test_the_work_directory_is_empty_afterwards(
    db: Session,
    sessions: sessionmaker[Session],
    store: InMemoryObjectStore,
    queue: FakeQueue,
    upload: bytes,
    tmp_path: Path,
) -> None:
    _, job_id = submit_upload(db, upload, queue)
    run(job_id, sessions, store, tmp_path)

    assert list(tmp_path.iterdir()) == []


# --- the upload waits in the spool, the job stores it (I3) ----------------------------------


def test_submitting_an_upload_writes_nothing_to_storage_and_leaves_it_in_the_spool(
    db: Session, store: InMemoryObjectStore, queue: FakeQueue, upload: bytes, upload_spool: Path
) -> None:
    """Storing the original is the slow part (2.37 s at 50 MiB), so it happens in the job."""
    submit_upload(db, upload, queue)

    assert store.put_count == 0
    sha = hashlib.sha256(upload).hexdigest()
    assert (upload_spool / sha).read_bytes() == upload
    assert [p.name for p in upload_spool.iterdir()] == [sha]  # no half-written leftovers


def test_the_job_stores_the_spooled_original_unchanged_and_removes_the_spool_file(
    db: Session,
    sessions: sessionmaker[Session],
    store: InMemoryObjectStore,
    queue: FakeQueue,
    upload: bytes,
    tmp_path: Path,
    upload_spool: Path,
) -> None:
    video_id, job_id = submit_upload(db, upload, queue)
    run(job_id, sessions, store, tmp_path)

    sha = hashlib.sha256(upload).hexdigest()
    assert store.get_bytes(source_key(sha)) == upload  # M1: byte for byte
    assert store.put_count == 1
    assert list(upload_spool.iterdir()) == []
    assert load(sessions, Video, video_id).status == "ready"


def test_a_spooled_stream_is_hashed_while_it_is_copied(upload_spool: Path) -> None:
    data = bytes(range(256)) * 40_000  # about 10 MB, read in several chunks
    spooled = spool_upload(io.BytesIO(data), upload_spool)

    assert spooled.sha256 == hashlib.sha256(data).hexdigest()
    assert spooled.size == len(data)
    assert spooled.path.parent == upload_spool and spooled.path.name.startswith("upload-")
    assert spooled.path.read_bytes() == data  # its own name until a job is queued for it


def test_a_damaged_spool_file_is_never_stored(
    db: Session,
    sessions: sessionmaker[Session],
    store: InMemoryObjectStore,
    queue: FakeQueue,
    upload: bytes,
    tmp_path: Path,
    upload_spool: Path,
) -> None:
    _, job_id = submit_upload(db, upload, queue)
    sha = hashlib.sha256(upload).hexdigest()
    (upload_spool / sha).write_bytes(upload[:-1])  # the disk lost the last byte

    run(job_id, sessions, store, tmp_path)

    assert load(sessions, Job, job_id).error_code == "STORAGE_NOT_FOUND"
    assert store.put_count == 0  # nothing stored under any key


def test_an_upload_of_a_video_that_is_already_ready_leaves_no_spool_file(
    db: Session,
    sessions: sessionmaker[Session],
    store: InMemoryObjectStore,
    queue: FakeQueue,
    upload: bytes,
    tmp_path: Path,
    upload_spool: Path,
) -> None:
    _, first = submit_upload(db, upload, queue)
    run(first, sessions, store, tmp_path)

    submit_upload(db, upload, queue)  # no job will run for it, so nothing may wait

    assert list(upload_spool.iterdir()) == []


def test_the_transcript_record_keeps_cross_speaker_overlaps_found_before_the_trim(
    db: Session,
    sessions: sessionmaker[Session],
    store: InMemoryObjectStore,
    queue: FakeQueue,
    upload: bytes,
    tmp_path: Path,
) -> None:
    """O1d: the stored words are trimmed, so the overlaps are kept beside them for the scan."""
    video_id, job_id = submit_upload(db, upload, queue)
    run(job_id, sessions, store, tmp_path)

    expected = MockSTT(FIXTURE).transcribe(tmp_path / "unused.wav")
    stored = load(sessions, TranscriptRecord, video_id).json["overlaps"]
    assert stored == [list(o) for o in expected.overlaps]


def test_the_transcript_records_which_speech_model_made_it(
    db: Session,
    sessions: sessionmaker[Session],
    store: InMemoryObjectStore,
    queue: FakeQueue,
    upload: bytes,
    tmp_path: Path,
) -> None:
    """I9: the manifest names the model intake really used, not the render worker's settings."""
    video_id, job_id = submit_upload(db, upload, queue)
    run(job_id, sessions, store, tmp_path)

    stt = load(sessions, TranscriptRecord, video_id).json["stt"]
    assert stt == {"provider": "mock", "model": FIXTURE.name, "version": "fixture"}


# --- dedupe ---------------------------------------------------------------------------------


def test_the_same_bytes_reuse_the_ready_video_and_do_no_new_work(
    db: Session,
    sessions: sessionmaker[Session],
    store: InMemoryObjectStore,
    queue: FakeQueue,
    upload: bytes,
    tmp_path: Path,
) -> None:
    first_video, first_job = submit_upload(db, upload, queue)
    run(first_job, sessions, store, tmp_path)

    second_video, second_job = submit_upload(db, upload, queue)

    assert second_video == first_video
    assert second_job != first_job
    assert len(queue.calls) == 1, "a ready video needs no second intake"
    job = load(sessions, Job, second_job)
    assert (job.status, job.progress, job.video_id) == ("done", 100, first_video)
    assert len(db.scalars(select(Video)).all()) == 1
    assert store.put_count == 1


def test_a_ready_video_from_an_older_intake_without_probe_facts_is_processed_again(
    db: Session,
    sessions: sessionmaker[Session],
    store: InMemoryObjectStore,
    queue: FakeQueue,
    upload: bytes,
    tmp_path: Path,
) -> None:
    """README, VIDEO_NOT_READY: 'upload it again' must fill the facts in, not reuse the old row."""
    video_id, first_job = submit_upload(db, upload, queue)
    run(first_job, sessions, store, tmp_path)
    with sessions() as old:  # what an intake from before the probe facts were kept left behind
        record = old.get(TranscriptRecord, video_id)
        assert record is not None
        record.json = {k: v for k, v in record.json.items() if k != "probe"}
        old.commit()

    again_video, again_job = submit_upload(db, upload, queue)
    assert again_video == video_id and len(queue.calls) == 2, "the old video needs a new intake"
    assert load(sessions, Job, again_job).status == "queued"
    run(again_job, sessions, store, tmp_path)

    assert load(sessions, Video, video_id).status == "ready"
    assert "probe" in load(sessions, TranscriptRecord, video_id).json
    assert store.put_count == 1  # the original is still stored once


def test_different_bytes_are_a_different_video(
    db: Session, store: InMemoryObjectStore, queue: FakeQueue, upload: bytes
) -> None:
    one, _ = submit_upload(db, upload, queue)
    two, _ = submit_upload(db, upload + b"\0", queue)

    assert one != two
    assert len(db.scalars(select(Video)).all()) == 2


# --- errors map to codes --------------------------------------------------------------------


class FailingStt:
    def __init__(self, error: Exception) -> None:
        self.error = error

    def transcribe(self, wav_path: Path) -> Transcript:
        raise self.error


@pytest.mark.parametrize(
    ("error", "code", "retryable", "video_status"),
    [
        (
            MediaError("STT_PROVIDER_UNAVAILABLE", "x", True),
            "STT_PROVIDER_UNAVAILABLE",
            True,
            "pending",
        ),
        (MediaError("STT_AUTH_FAILED", "x", False), "STT_AUTH_FAILED", False, "failed"),
        (MediaError("NO_SPEECH_DETECTED", "x", False), "NO_SPEECH_DETECTED", False, "failed"),
        (RuntimeError("boom"), "INTAKE_INTERNAL_ERROR", False, "failed"),
    ],
)
def test_an_stt_failure_fails_the_job_with_its_code(
    db: Session,
    sessions: sessionmaker[Session],
    store: InMemoryObjectStore,
    queue: FakeQueue,
    upload: bytes,
    tmp_path: Path,
    error: Exception,
    code: str,
    retryable: bool,
    video_status: str,
) -> None:
    video_id, job_id = submit_upload(db, upload, queue)

    run(job_id, sessions, store, tmp_path, stt=FailingStt(error))

    job = load(sessions, Job, job_id)
    assert (job.status, job.progress, job.error_code, job.retryable) == (
        "failed",
        30,
        code,
        retryable,
    )
    assert load(sessions, Video, video_id).status == video_status
    assert load(sessions, TranscriptRecord, video_id) is None
    assert list(tmp_path.iterdir()) == []
    assert "boom" not in (job.error_code or "")


def test_a_video_with_no_audio_fails_before_speech_to_text(
    db: Session,
    sessions: sessionmaker[Session],
    store: InMemoryObjectStore,
    queue: FakeQueue,
    silent_video_clip: Path,
    tmp_path: Path,
) -> None:
    video_id, job_id = submit_upload(db, silent_video_clip.read_bytes(), queue)

    run(job_id, sessions, store, tmp_path, stt=FailingStt(AssertionError("must not be called")))

    job = load(sessions, Job, job_id)
    assert (job.status, job.error_code, job.retryable) == ("failed", "NO_AUDIO_TRACK", False)
    assert load(sessions, Video, video_id).status == "failed"


def test_a_missing_original_is_a_storage_failure(
    db: Session,
    sessions: sessionmaker[Session],
    store: InMemoryObjectStore,
    queue: FakeQueue,
    upload: bytes,
    tmp_path: Path,
    upload_spool: Path,
) -> None:
    _, job_id = submit_upload(db, upload, queue)
    for waiting in upload_spool.iterdir():  # and the spooled copy is gone too (ADR-0010)
        waiting.unlink()

    run(job_id, sessions, InMemoryObjectStore(), tmp_path)  # a store that never saw the upload

    job = load(sessions, Job, job_id)
    assert (job.status, job.error_code) == ("failed", "STORAGE_NOT_FOUND")


def test_after_a_retryable_failure_the_same_upload_is_tried_again_on_the_same_video(
    db: Session,
    sessions: sessionmaker[Session],
    store: InMemoryObjectStore,
    queue: FakeQueue,
    upload: bytes,
    tmp_path: Path,
) -> None:
    video_id, job_id = submit_upload(db, upload, queue)
    run(
        job_id,
        sessions,
        store,
        tmp_path,
        stt=FailingStt(MediaError("STT_PROVIDER_UNAVAILABLE", "down", True)),
    )

    again_video, again_job = submit_upload(db, upload, queue)
    run(again_job, sessions, store, tmp_path)

    assert again_video == video_id
    assert len(queue.calls) == 2
    assert load(sessions, Video, video_id).status == "ready"
    assert load(sessions, Job, again_job).status == "done"
    assert load(sessions, Job, job_id).status == "failed", "history of the failure is kept"


# --- the worker log keeps what the job row must not -----------------------------------------


def test_an_unexpected_error_is_logged_with_its_traceback_but_not_stored(
    db: Session,
    sessions: sessionmaker[Session],
    store: InMemoryObjectStore,
    queue: FakeQueue,
    upload: bytes,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _, job_id = submit_upload(db, upload, queue)

    with caplog.at_level(logging.WARNING, logger="app.jobs.intake"):
        run(job_id, sessions, store, tmp_path, stt=FailingStt(RuntimeError("secret-detail-42")))

    [record] = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert job_id in record.getMessage()
    assert "INTAKE_INTERNAL_ERROR" in record.getMessage()
    assert record.exc_info is not None
    assert "secret-detail-42" in str(record.exc_info[1])  # the cause is in the log...
    job = load(sessions, Job, job_id)
    assert "secret-detail-42" not in repr((job.status, job.error_code))  # ...not in the row


def test_a_known_failure_logs_one_warning_with_its_code_and_no_traceback(
    db: Session,
    sessions: sessionmaker[Session],
    store: InMemoryObjectStore,
    queue: FakeQueue,
    upload: bytes,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _, job_id = submit_upload(db, upload, queue)

    with caplog.at_level(logging.WARNING, logger="app.jobs.intake"):
        run(
            job_id,
            sessions,
            store,
            tmp_path,
            stt=FailingStt(MediaError("STT_AUTH_FAILED", "x", False)),
        )

    [record] = caplog.records
    assert record.levelno == logging.WARNING
    assert job_id in record.getMessage() and "STT_AUTH_FAILED" in record.getMessage()
    assert record.exc_info is None


def test_a_good_run_logs_nothing_at_warning_or_above(
    db: Session,
    sessions: sessionmaker[Session],
    store: InMemoryObjectStore,
    queue: FakeQueue,
    upload: bytes,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _, job_id = submit_upload(db, upload, queue)

    with caplog.at_level(logging.WARNING, logger="app.jobs.intake"):
        run(job_id, sessions, store, tmp_path)

    assert caplog.records == []


# --- the job gets enough time, and running out of it is a clear, retryable failure ----------


def test_the_job_is_queued_with_the_configured_timeout_not_rqs_180_seconds(
    db: Session, store: InMemoryObjectStore, queue: FakeQueue, upload: bytes
) -> None:
    submit_upload(db, upload, queue)

    [(_, _, kwargs)] = queue.calls
    assert kwargs == {"job_timeout": MediaSettings().intake_job_timeout_s}
    assert kwargs["job_timeout"] > 180


def test_a_caller_can_ask_for_a_different_timeout(
    db: Session, store: InMemoryObjectStore, queue: FakeQueue, upload: bytes
) -> None:
    submit_upload(db, upload, queue, job_timeout_s=42)

    assert queue.calls[0][2] == {"job_timeout": 42}


def test_the_default_timeout_outlasts_the_slowest_stages_added_together() -> None:
    settings = MediaSettings()

    assert (
        settings.intake_job_timeout_s > settings.stt_timeout_s + 2 * settings.media_tool_timeout_s
    )


def test_the_timeout_is_a_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("INTAKE_JOB_TIMEOUT_S", "7200")

    assert MediaSettings().intake_job_timeout_s == 7200


def test_an_rq_timeout_is_a_retryable_failure_and_the_video_can_be_tried_again(
    db: Session,
    sessions: sessionmaker[Session],
    store: InMemoryObjectStore,
    queue: FakeQueue,
    upload: bytes,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    video_id, job_id = submit_upload(db, upload, queue)

    with caplog.at_level(logging.WARNING, logger="app.jobs.intake"):
        run(job_id, sessions, store, tmp_path, stt=FailingStt(JobTimeoutException("180")))

    job = load(sessions, Job, job_id)
    assert (job.status, job.error_code, job.retryable) == ("failed", "INTAKE_TIMEOUT", True)
    assert load(sessions, Video, video_id).status == "pending"
    assert [r.levelno for r in caplog.records] == [logging.WARNING]  # expected: no traceback
    assert list(tmp_path.iterdir()) == []


def test_intake_stores_one_vector_per_sentence_for_topic_search(
    db: Session,
    sessions: sessionmaker[Session],
    store: InMemoryObjectStore,
    queue: FakeQueue,
    upload: bytes,
    tmp_path: Path,
) -> None:
    """A2c: sentences are embedded once, at intake, so a topic search needs only the query."""
    from app.media.embed import MockEmbedder
    from app.media.sentences import segment_sentences

    video_id, job_id = submit_upload(db, upload, queue)
    run(job_id, sessions, store, tmp_path)

    record = load(sessions, TranscriptRecord, video_id)
    stored = record.json["embeddings"]
    assert stored["model"] == MockEmbedder.model
    words = MockSTT(FIXTURE).transcribe(tmp_path / "unused.wav").words
    expected = segment_sentences(words, MediaSettings().sentence_rules()).sentences
    assert [s["id"] for s in stored["sentences"]] == [s.id for s in expected]
    assert all(
        len(s["vector"]) == len(stored["sentences"][0]["vector"]) for s in stored["sentences"]
    )
