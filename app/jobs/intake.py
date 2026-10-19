"""Intake: original -> probe/normalise -> speech to text -> transcript + silence map -> ready.

`submit_upload` is what the API calls; `run_intake` is the job body with every dependency
injected, so tests call it directly. `intake_job` is the RQ entry point that wires the real ones.
Progress is committed after each stage finishes, so a second session always sees how far we got.
"""

import hashlib
import json
import logging
import tempfile
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

from rq.job import Dependency
from rq.timeouts import JobTimeoutException
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.db import Job, JobCallback, TranscriptRecord, Video, get_session_factory
from app.jobs.callback_config import CallbackSettings
from app.logs import bind, configure_logging, current_correlation_id
from app.media.config import MediaSettings
from app.media.errors import MediaError
from app.media.normalise import normalise
from app.media.stt import SttProvider, get_stt
from app.storage import get_store
from app.storage.base import ObjectStore, StorageError
from app.storage.sources import put_source, source_key

log = logging.getLogger(__name__)

INTERNAL_ERROR = "INTAKE_INTERNAL_ERROR"
TIMEOUT_ERROR = "INTAKE_TIMEOUT"
_RETRYABLE_STORAGE = {"STORAGE_UNAVAILABLE"}


class Queue(Protocol):
    def enqueue(self, func: Callable[..., Any], *args: Any, **kwargs: Any) -> Any: ...


def queue_kwargs(timeout: int) -> dict[str, Any]:
    """job_timeout, plus the correlation id of the request that queued the job when there is one."""
    kwargs: dict[str, Any] = {"job_timeout": timeout}
    correlation_id = current_correlation_id()
    if correlation_id is not None:
        kwargs["correlation_id"] = correlation_id
    return kwargs


CALLBACK_JOB = "app.jobs.callbacks.callback_job"  # by name: delivery imports this module, not back


def add_callback(session: Session, job_id: str, url: str | None) -> None:
    """Record where to tell the caller, in the same commit as the job. Call after `session.add(job)`."""
    if url:
        session.flush()  # the job row first: the callback refers to it
        session.add(JobCallback(job_id=job_id, url=url))


def enqueue_callback(queue: Queue, job_id: str, *, after: Any = None) -> None:
    """Queue the delivery of a job's callback; `after` (the job's own RQ job) must be over first.

    allow_failure is part of the Dependency, not a keyword of enqueue: given loose, RQ would pass it
    on to the job function. A job RQ counts as failed has still ended, and its caller should hear.
    """
    settings = CallbackSettings()
    kwargs = queue_kwargs(settings.job_timeout_s)
    if after is not None:
        kwargs["depends_on"] = Dependency(jobs=[after], allow_failure=True)
    queue.enqueue(CALLBACK_JOB, job_id, **kwargs)


def video_id_for(sha256_hex: str) -> str:
    return f"v_{sha256_hex[:16]}"


def has_edit_facts(video: Video, document: dict[str, Any] | None) -> bool:
    """Everything a session needs from intake. An intake from before the probe facts were kept
    left a 'ready' video without them (README, VIDEO_NOT_READY)."""
    return (
        document is not None
        and document.get("probe") is not None
        and video.fps_num is not None
        and video.fps_den is not None
        and bool(video.duration_ms)
    )


def claim_video(session: Session, sha256_hex: str) -> Video:
    """The video for these bytes: found, or created pending. A failed one, or a ready one an
    older intake left without its probe facts, is reset to pending so it is processed again."""
    video = session.scalar(select(Video).where(Video.sha256 == sha256_hex))
    if video is None:
        video = Video(id=video_id_for(sha256_hex), sha256=sha256_hex, status="pending")
        session.add(video)
    elif video.status == "failed":
        video.status = "pending"  # the same bytes were sent again: try again
    elif video.status == "ready":
        record = session.get(TranscriptRecord, video.id)
        if not has_edit_facts(video, None if record is None else record.json):
            video.status = "pending"  # "upload it again" fills the facts in
    return video


def submit_upload(
    session: Session,
    store: ObjectStore,
    data: bytes,
    queue: Queue,
    *,
    job_timeout_s: int | None = None,
    callback_url: str | None = None,
) -> tuple[str, str]:
    """Store the original, find or create its video, and queue an intake. -> (video_id, job_id).

    The job may run for `job_timeout_s` (default: INTAKE_JOB_TIMEOUT_S) before RQ stops it.
    With `callback_url`, the caller is told when the job ends; a job that is already done (the
    same file was sent before) is reported at once.
    """
    put_source(store, data)
    video = claim_video(session, hashlib.sha256(data).hexdigest())

    job = Job(id=str(uuid.uuid4()), kind="intake", video_id=video.id)
    if video.status == "ready":  # dedupe: the work is already done
        job.status, job.progress = "done", 100
    session.add(job)
    add_callback(session, job.id, callback_url)
    session.commit()
    if job.status == "queued":  # only after the commit, so the worker can find the rows
        timeout = job_timeout_s or MediaSettings().intake_job_timeout_s
        queued = queue.enqueue(intake_job, job.id, **queue_kwargs(timeout))
        if callback_url:
            enqueue_callback(queue, job.id, after=queued)
    elif callback_url:  # nothing to wait for
        enqueue_callback(queue, job.id)
    return video.id, job.id


def run_intake(
    job_id: str,
    *,
    session_factory: "sessionmaker[Session]",
    store: ObjectStore,
    stt: SttProvider,
    work_dir: Path,
    correlation_id: str | None = None,
) -> None:
    with bind(correlation_id=correlation_id, job_id=job_id), session_factory() as session:
        job = session.get(Job, job_id)
        if job is None or job.video_id is None:
            raise ValueError(f"unknown intake job {job_id!r}")
        video = session.get(Video, job.video_id)
        assert video is not None
        try:
            _run_stages(session, job, video, store, stt, work_dir)
        except Exception as error:
            code, retryable = _classify(error)
            if isinstance(error, MediaError | StorageError | JobTimeoutException):
                # expected: the code says it all
                log.warning("intake job %s failed: %s (retryable=%s)", job_id, code, retryable)
            else:  # the job row keeps only the code, so the cause must be kept here
                log.exception("intake job %s failed: %s", job_id, code)
            session.rollback()
            job.status, job.error_code, job.retryable = "failed", code, retryable
            if not retryable:
                video.status = "failed"
            session.commit()


def _classify(error: Exception) -> tuple[str, bool]:
    if isinstance(error, JobTimeoutException):  # RQ ran out of time; the same upload may fit later
        return TIMEOUT_ERROR, True
    if isinstance(error, MediaError):
        return error.code, error.retryable
    if isinstance(error, StorageError):
        return error.code, error.code in _RETRYABLE_STORAGE
    return INTERNAL_ERROR, False  # unknown: never echo its message into the job row


def _advance(session: Session, job: Job, progress: int) -> None:
    job.status, job.progress = "running", progress
    session.commit()


def _run_stages(
    session: Session,
    job: Job,
    video: Video,
    store: ObjectStore,
    stt: SttProvider,
    work_dir: Path,
) -> None:
    with tempfile.TemporaryDirectory(dir=work_dir) as tmp:
        scratch = Path(tmp)
        source = scratch / "original"
        source.write_bytes(store.get_bytes(source_key(video.sha256)))
        _advance(session, job, 10)

        media = normalise(source, scratch)
        _advance(session, job, 30)

        transcript = stt.transcribe(media.wav_path)
        _advance(session, job, 70)

        # One commit: the video is "ready" exactly when its transcript row exists.
        session.merge(
            TranscriptRecord(
                video_id=video.id,
                json={
                    "words": json.loads(transcript.canonical_json()),
                    "warnings": [*media.warnings, *transcript.warnings],
                    "silences": [[s.start_ms, s.end_ms] for s in media.silences],
                    # what a session needs to describe the original (Source) without a new probe
                    "probe": {
                        "width": media.probe.width,
                        "height": media.probe.height,
                        "has_audio": media.probe.has_audio,
                    },
                },
            )
        )
        video.duration_ms = media.probe.duration_ms
        video.fps_num = media.probe.fps.numerator
        video.fps_den = media.probe.fps.denominator
        video.status = "ready"
        job.status, job.progress = "done", 100
        session.commit()


def intake_job(job_id: str, correlation_id: str | None = None) -> None:
    """RQ entry point."""
    configure_logging()
    run_intake(
        job_id,
        correlation_id=correlation_id,
        session_factory=get_session_factory(),
        store=get_store(),
        stt=get_stt(MediaSettings()),
        work_dir=Path(tempfile.gettempdir()),
    )
