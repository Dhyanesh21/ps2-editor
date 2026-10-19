"""One-off live check: enqueue intake through RQ for each video, wait, check the transcript.

Runs INSIDE the compose network (Postgres and Redis are not published to the host). From the
project root, after `docker compose up -d --build`:

    docker compose run --rm -v "$PWD/samples:/samples:ro" -v "$PWD/prototypes:/proto:ro" api \
        python /proto/enqueue_intake.py /samples/me_short.mp4 /samples/me_1speaker.mp4

Videos run one after the other, in the order given. The real worker does the work, so read its
log afterwards:  docker compose logs worker

With a Deepgram key in .env this SENDS the audio to Deepgram (paid, mip_opt_out as configured).
With no key the worker uses the mock, which returns a fixed fixture whatever the audio, so the
planted-word check would prove nothing; the script refuses unless you pass --allow-mock.
"""

import os
import re
import sys
import time
from collections.abc import Sequence
from pathlib import Path

from redis import Redis
from rq import Queue

from app.db import Job, TranscriptRecord, Video, get_session_factory
from app.jobs.intake import submit_upload
from app.media.config import MediaSettings
from app.media.stt import MockSTT, get_stt
from app.storage import get_store

POLL_S = 2
WAIT_S = 30 * 60

# What was planted in the recordings: (label, words, how many are expected; None = at least one)
EXPECTED: list[tuple[str, tuple[str, ...], int | None]] = [
    ("welcome to the channel", ("welcome", "to", "the", "channel"), None),
    ("um", ("um",), None),
    ("uh", ("uh",), None),
    ("pricing x3", ("pricing",), 3),
    ("damn", ("damn",), None),
]


def tokens(words: Sequence[dict[str, object]]) -> list[str]:
    return [re.sub(r"[^\w']", "", str(w["text"]).lower()) for w in words]


def find(words: Sequence[dict[str, object]], phrase: tuple[str, ...]) -> list[int]:
    """0-based positions where `phrase` starts, ignoring case and punctuation."""
    flat = tokens(words)
    return [
        i for i in range(len(flat) - len(phrase) + 1) if tuple(flat[i : i + len(phrase)]) == phrase
    ]


def wait_for(sessions, job_id: str) -> Job:  # type: ignore[no-untyped-def]
    shown = None
    deadline = time.monotonic() + WAIT_S
    while time.monotonic() < deadline:
        with sessions() as session:
            job = session.get(Job, job_id)
            assert job is not None
            state = (job.status, job.progress)
            if state != shown:
                print(f"  job {job_id[:8]}: {job.status} {job.progress}%")
                shown = state
            if job.status in ("done", "failed"):
                return job
        time.sleep(POLL_S)
    sys.exit(f"gave up after {WAIT_S // 60} min; the job may be stuck (see the worker log)")


def check(sessions, video_id: str) -> None:  # type: ignore[no-untyped-def]
    with sessions() as session:
        video = session.get(Video, video_id)
        record = session.get(TranscriptRecord, video_id)
        assert video is not None and record is not None
        doc = record.json
        words = doc["words"]
        speakers = sorted({w["speaker"] for w in words if w["speaker"]})
        print(
            f"  video {video.id}: {video.status}, {video.duration_ms} ms, "
            f"{video.fps_num}/{video.fps_den} fps"
        )
        print(
            f"  transcript: {len(words)} words, speakers={speakers}, "
            f"silences={len(doc['silences'])}, warnings={doc['warnings']}"
        )
        for label, phrase, wanted in EXPECTED:
            hits = find(words, phrase)
            ok = bool(hits) if wanted is None else len(hits) == wanted
            where = ", ".join(f"{words[i]['id']}@{words[i]['start_ms']}ms" for i in hits[:5])
            print(f"  [{'ok' if ok else 'NOT AS PLANTED'}] {label}: found {len(hits)} {where}")


def main(paths: list[Path], allow_mock: bool) -> None:
    stt = get_stt(MediaSettings())
    print(f"worker speech-to-text: {type(stt).__name__}")
    if isinstance(stt, MockSTT) and not allow_mock:
        sys.exit("no Deepgram key: the mock returns a fixed fixture, so the check proves nothing")

    store = get_store()
    store.ensure_bucket()
    sessions = get_session_factory()
    # No timeout set here on purpose: submit_upload passes INTAKE_JOB_TIMEOUT_S itself, so this
    # script exercises the same path the app will use.
    queue = Queue(connection=Redis.from_url(os.environ["REDIS_URL"]))

    failed = False
    for path in paths:
        print(f"\n== {path.name} ({path.stat().st_size / 1e6:.0f} MB)")
        data = path.read_bytes()
        with sessions() as session:
            video_id, job_id = submit_upload(session, store, data, queue)
        del data
        job = wait_for(sessions, job_id)
        if job.status == "failed":
            print(f"  FAILED: {job.error_code} (retryable={job.retryable}); see the worker log")
            failed = True
            continue
        check(sessions, video_id)
    print("\nNow read the worker log:  docker compose logs worker")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if not args:
        sys.exit(__doc__)
    main([Path(a) for a in args], allow_mock="--allow-mock" in sys.argv)
