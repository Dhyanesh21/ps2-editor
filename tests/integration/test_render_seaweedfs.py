"""The render job against live SeaweedFS (I7, M1): outputs land under renders/<job_id>/ and the
original object is byte-for-byte what was uploaded."""

import hashlib
import json
import shutil
from pathlib import Path

import pytest
from sqlalchemy.orm import sessionmaker

from app.db import Job, Video, init_db, make_engine
from app.jobs.render import RenderRequest, output_key, run_render, submit_render
from app.media.config import MediaSettings
from app.parser.config import LlmSettings
from app.storage.s3 import S3ObjectStore
from app.storage.sources import put_source, source_key
from tests.fixtures import media
from tests.fixtures.timelines import plain_timeline

pytestmark = pytest.mark.integration


class _Queue:
    def enqueue(self, *args: object, **kwargs: object) -> None:
        pass


def test_render_outputs_round_trip_through_seaweedfs(
    s3_store: S3ObjectStore, tmp_path: Path
) -> None:
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not found on PATH")
    clip = media.make_beep_flash_clip(tmp_path / "clip.mp4", seconds=8)
    data = clip.read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    put_source(s3_store, data)

    engine = make_engine("sqlite://")
    init_db(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)
    with sessions() as session:
        session.merge(Video(id=f"v_{sha[:16]}", sha256=sha, status="ready"))
        session.commit()
        timeline = plain_timeline(240, (30000, 1001))
        timeline = timeline.model_copy(
            update={"source": timeline.source.model_copy(update={"sha256": sha})}
        )
        request = RenderRequest(video_id=f"v_{sha[:16]}", timeline=timeline)
        job_id = submit_render(session, request, _Queue())

    work = tmp_path / "work"
    work.mkdir()
    run_render(
        job_id,
        request.model_dump_json(),
        session_factory=sessions,
        store=s3_store,
        work_dir=work,
        media_settings=MediaSettings(_env_file=None, deepgram_api_key="", stt_provider="mock"),
        llm_settings=LlmSettings(_env_file=None, llm_provider="mock"),
    )

    with sessions() as session:
        job = session.get(Job, job_id)
        assert job is not None and (job.status, job.error_code) == ("done", None)
    manifest = json.loads(s3_store.get_bytes(output_key(job_id, "manifest.json")))
    output = s3_store.get_bytes(manifest["output"]["key"])
    assert hashlib.sha256(output).hexdigest() == manifest["output"]["sha256"]
    assert output[4:8] == b"ftyp"
    assert manifest["sync"]["ok"] is True
    for name in ("captions.srt", "captions.vtt", "captions.ass"):
        assert s3_store.exists(output_key(job_id, name))
    assert s3_store.get_bytes(source_key(sha)) == data  # M1: the original is unchanged
