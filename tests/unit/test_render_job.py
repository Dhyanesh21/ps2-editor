"""The render job (M1, M5, I7, I9), run as a plain function with an in-memory store and SQLite.

The video is a real generated clip and ffmpeg really runs: the job's whole point is the file.
"""

import hashlib
import itertools
import json
import logging
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr
from rq.timeouts import JobTimeoutException
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.db import Job, Video, init_db, make_engine
from app.engine.hashing import timeline_hash
from app.engine.models import (
    CaptionStyle,
    Duck,
    Music,
    MusicAsset,
    Timeline,
    TimelineCaption,
    WholeVideoPlacement,
    WordAnchor,
)
from app.jobs import render as render_job_module
from app.jobs.errors import ServiceError
from app.jobs.render import (
    RenderRequest,
    RenderRights,
    output_key,
    run_render,
    submit_render,
)
from app.media.config import MediaSettings
from app.parser.config import LlmSettings
from app.storage.memory import InMemoryObjectStore
from app.storage.sources import put_source, source_key
from tests.fixtures import media
from tests.fixtures.timelines import plain_timeline

NTSC = (30000, 1001)
FRAMES = 240


class FakeQueue:
    def __init__(self) -> None:
        self.calls: list[tuple[Callable[..., Any], tuple[Any, ...], dict[str, Any]]] = []

    def enqueue(self, func: Callable[..., Any], *args: Any, **kwargs: Any) -> None:
        self.calls.append((func, args, kwargs))


@pytest.fixture(autouse=True)
def _no_provider_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    """The container carries real keys; these tests must pick the mocks regardless."""
    for name in (
        "DEEPGRAM_API_KEY", "GROQ_API_KEY", "STT_PROVIDER", "LLM_PROVIDER", "STT_MODEL",
        "LLM_MODEL", "LLM_FALLBACK_MODEL", "STT_USD_PER_MINUTE", "RENDER_JOB_TIMEOUT_S",
    ):  # fmt: skip
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def engine() -> Engine:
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


@pytest.fixture(scope="module")
def beep_clip(clip_dir: Path) -> Path:
    return media.make_beep_flash_clip(clip_dir / "job_beep.mp4", seconds=8, fps=NTSC)


class Video_:
    """A video that has been through intake: original stored, row `ready`."""

    def __init__(self, video_id: str, sha: str) -> None:
        self.video_id, self.sha = video_id, sha


def ready_video(db: Session, store: InMemoryObjectStore, clip: Path) -> Video_:
    data = clip.read_bytes()
    put_source(store, data)
    sha = hashlib.sha256(data).hexdigest()
    video = Video(id=f"v_{sha[:16]}", sha256=sha, status="ready", duration_ms=8008)
    video.fps_num, video.fps_den = NTSC
    db.add(video)
    db.commit()
    return Video_(video.id, sha)


def timeline_for(video: Video_, frames: int = FRAMES, **kwargs: Any) -> Timeline:
    timeline = plain_timeline(frames, NTSC, **kwargs)
    return timeline.model_copy(
        update={"source": timeline.source.model_copy(update={"sha256": video.sha})}
    )


def request_for(video: Video_, **kwargs: Any) -> RenderRequest:
    timeline = kwargs.pop("timeline", None) or timeline_for(video)
    return RenderRequest(video_id=video.video_id, timeline=timeline, **kwargs)


def submit_and_run(
    db: Session,
    sessions: sessionmaker[Session],
    store: InMemoryObjectStore,
    queue: FakeQueue,
    request: RenderRequest,
    work_dir: Path,
    **kwargs: Any,
) -> str:
    job_id = submit_render(db, request, queue)
    _, (queued_id, request_json), _ = queue.calls[-1]
    run_render(
        queued_id,
        request_json,
        session_factory=sessions,
        store=store,
        work_dir=work_dir,
        media_settings=kwargs.pop("media_settings", MediaSettings(_env_file=None)),
        llm_settings=kwargs.pop("llm_settings", LlmSettings(_env_file=None)),
        **kwargs,
    )
    assert queued_id == job_id
    return job_id


def load_job(sessions: sessionmaker[Session], job_id: str) -> Job:
    with sessions() as session:
        job = session.get(Job, job_id)
        assert job is not None
        return job


def manifest_of(store: InMemoryObjectStore, job_id: str) -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads(store.get_bytes(output_key(job_id, "manifest.json")))
    return loaded


# --- submit -------------------------------------------------------------------------------
def test_submit_queues_a_render_job_after_the_row_exists(
    db: Session, store: InMemoryObjectStore, queue: FakeQueue, beep_clip: Path
) -> None:
    video = ready_video(db, store, beep_clip)
    job_id = submit_render(db, request_for(video), queue)
    job = db.get(Job, job_id)
    assert job is not None
    assert (job.kind, job.status, job.video_id) == ("render", "queued", video.video_id)
    (func, args, kwargs) = queue.calls[0]
    assert func is render_job_module.render_job
    assert args[0] == job_id
    assert kwargs["job_timeout"] == MediaSettings(_env_file=None).render_job_timeout_s


def test_submit_refuses_an_unknown_or_unready_video(
    db: Session, store: InMemoryObjectStore, queue: FakeQueue, beep_clip: Path
) -> None:
    video = ready_video(db, store, beep_clip)
    with pytest.raises(ServiceError) as unknown:
        submit_render(db, request_for(Video_("v_nope", video.sha)), queue)
    assert unknown.value.code == "NOT_FOUND"
    row = db.get(Video, video.video_id)
    assert row is not None
    row.status = "pending"
    db.commit()
    with pytest.raises(ServiceError) as not_ready:
        submit_render(db, request_for(video), queue)
    assert not_ready.value.code == "VIDEO_NOT_READY"
    assert queue.calls == []


def test_a_timeline_for_a_different_original_is_refused(
    db: Session, store: InMemoryObjectStore, queue: FakeQueue, beep_clip: Path
) -> None:
    video = ready_video(db, store, beep_clip)
    other = timeline_for(Video_(video.video_id, "f" * 64))
    with pytest.raises(ServiceError) as mismatch:
        submit_render(db, request_for(video, timeline=other), queue)
    assert mismatch.value.code == "TIMELINE_SOURCE_MISMATCH"


# --- the happy path -------------------------------------------------------------------------
def test_a_good_render_ends_done_with_every_output_uploaded(
    db: Session,
    sessions: sessionmaker[Session],
    store: InMemoryObjectStore,
    queue: FakeQueue,
    beep_clip: Path,
    tmp_path: Path,
) -> None:
    video = ready_video(db, store, beep_clip)
    job_id = submit_and_run(db, sessions, store, queue, request_for(video), tmp_path)
    job = load_job(sessions, job_id)
    assert (job.status, job.progress, job.error_code) == ("done", 100, None)
    for name in ("output.mp4", "captions.srt", "captions.vtt", "captions.ass", "manifest.json"):
        assert store.exists(output_key(job_id, name)), name
    assert not store.exists(output_key(job_id, "preview_720p.mp4"))
    assert store.get_bytes(output_key(job_id, "output.mp4"))[4:8] == b"ftyp"  # an MP4


def test_outputs_are_stored_under_renders_job_id(
    db: Session,
    sessions: sessionmaker[Session],
    store: InMemoryObjectStore,
    queue: FakeQueue,
    beep_clip: Path,
    tmp_path: Path,
) -> None:
    video = ready_video(db, store, beep_clip)
    job_id = submit_and_run(db, sessions, store, queue, request_for(video), tmp_path)
    keys = {k for k in store._objects if not k.startswith("sources/")}
    assert keys == {
        f"renders/{job_id}/{name}"
        for name in ("output.mp4", "captions.srt", "captions.vtt", "captions.ass", "manifest.json")
    }
    manifest = manifest_of(store, job_id)
    assert manifest["output"]["key"] == f"renders/{job_id}/output.mp4"
    data = store.get_bytes(manifest["output"]["key"])
    assert manifest["output"]["sha256"] == hashlib.sha256(data).hexdigest()
    assert manifest["output"]["bytes"] == len(data)


def test_original_object_is_unchanged(
    db: Session,
    sessions: sessionmaker[Session],
    store: InMemoryObjectStore,
    queue: FakeQueue,
    beep_clip: Path,
    tmp_path: Path,
) -> None:
    video = ready_video(db, store, beep_clip)
    before = store.get_bytes(source_key(video.sha))
    puts = store.put_count
    job_id = submit_and_run(db, sessions, store, queue, request_for(video), tmp_path)
    assert store.get_bytes(source_key(video.sha)) == before
    assert hashlib.sha256(before).hexdigest() == video.sha
    assert store.put_count == puts + 5  # only the five outputs were written
    assert beep_clip.read_bytes() == before
    assert load_job(sessions, job_id).status == "done"


def test_the_work_directory_is_cleaned_up(
    db: Session,
    sessions: sessionmaker[Session],
    store: InMemoryObjectStore,
    queue: FakeQueue,
    beep_clip: Path,
    tmp_path: Path,
) -> None:
    video = ready_video(db, store, beep_clip)
    submit_and_run(db, sessions, store, queue, request_for(video), tmp_path)
    assert list(tmp_path.iterdir()) == []


# --- the manifest ---------------------------------------------------------------------------
def test_manifest_has_every_required_field(
    db: Session,
    sessions: sessionmaker[Session],
    store: InMemoryObjectStore,
    queue: FakeQueue,
    beep_clip: Path,
    tmp_path: Path,
) -> None:
    video = ready_video(db, store, beep_clip)
    request = request_for(
        video, rights=RenderRights(source_licence="own work", source_consent="given")
    )
    job_id = submit_and_run(db, sessions, store, queue, request, tmp_path)
    m = manifest_of(store, job_id)

    assert m["schema"] == "render-manifest/1"
    assert m["job_id"] == job_id and m["video_id"] == video.video_id
    assert m["timeline_hash"] == timeline_hash(request.timeline)
    # models/providers and versions: STT, LLM, embeddings, ffmpeg
    assert m["models"]["stt"]["provider"] == "mock"
    assert m["models"]["stt"]["model"] == "nova-2"
    assert m["models"]["llm"]["provider"] == "mock"
    assert m["models"]["llm"]["model"] == "openai/gpt-oss-120b"
    assert m["models"]["llm"]["fallback_model"] == "openai/gpt-oss-20b"
    assert m["models"]["embeddings"]["model"] is None
    assert "Task 7.1" in m["models"]["embeddings"]["reason"]
    assert m["models"]["ffmpeg"]["version"].startswith("ffmpeg version")
    # settings, seed, timings, cost, warnings
    assert m["settings"]["preset"] == "podcast"
    assert m["settings"]["video"]["codec"] == "libx264"
    assert m["settings"]["music_seeds"] == {}
    assert set(m["timings_ms"]) >= {"fetch", "prepare", "render", "sync_check", "upload", "total"}
    assert m["cost_estimate"]["currency"] == "USD"
    assert isinstance(m["warnings"], list)
    # licence and rights
    assert m["rights"]["source_video"] == {
        "licence": "own work", "consent": "given", "declared": True,
    }  # fmt: skip
    assert m["rights"]["music"] == []
    assert {x["name"] for x in m["rights"]["models"]} >= {"nova-2", "openai/gpt-oss-120b", "ffmpeg"}
    assert all(x["licence"] for x in m["rights"]["models"])
    # measured sync
    assert m["sync"]["ok"] is True
    assert isinstance(m["sync"]["av_offset_frames"], float)
    assert m["sync"]["length_diff_frames"] <= 1
    assert m["sync"]["expected_frames"] == FRAMES == m["sync"]["video_frames"]


def test_no_api_key_ever_reaches_the_manifest(
    db: Session,
    sessions: sessionmaker[Session],
    store: InMemoryObjectStore,
    queue: FakeQueue,
    beep_clip: Path,
    tmp_path: Path,
) -> None:
    video = ready_video(db, store, beep_clip)
    secret = "sk-test-DO-NOT-LEAK-1234"
    job_id = submit_and_run(
        db, sessions, store, queue, request_for(video), tmp_path,
        media_settings=MediaSettings(_env_file=None, deepgram_api_key=SecretStr(secret)),
        llm_settings=LlmSettings(_env_file=None, groq_api_key=SecretStr(secret)),
    )  # fmt: skip
    text = store.get_bytes(output_key(job_id, "manifest.json")).decode()
    assert secret not in text
    m = json.loads(text)
    assert m["models"]["stt"]["provider"] == "deepgram"  # a key selects the real provider
    assert m["models"]["llm"]["provider"] == "groq"


def test_the_manifest_names_the_configured_llm_provider_and_its_licence(
    db: Session,
    sessions: sessionmaker[Session],
    store: InMemoryObjectStore,
    queue: FakeQueue,
    beep_clip: Path,
    tmp_path: Path,
) -> None:
    """ADR-0015: the provider and licence come from settings, never from a 'groq' check."""
    video = ready_video(db, store, beep_clip)
    other = LlmSettings(
        _env_file=None,
        llm_provider="openai_compat",
        llm_base_url="https://llm.example/v1/chat/completions",
        llm_api_key=SecretStr("other-provider-key-456"),
        llm_licence="Vendor terms v2",
    )
    job_id = submit_and_run(
        db, sessions, store, queue, request_for(video), tmp_path, llm_settings=other
    )
    text = store.get_bytes(output_key(job_id, "manifest.json")).decode()
    assert "other-provider-key-456" not in text
    m = json.loads(text)
    assert m["models"]["llm"]["provider"] == "openai_compat"
    llm = [item for item in m["rights"]["models"] if item["kind"].startswith("language model")]
    assert {item["licence"] for item in llm} == {"Vendor terms v2"}
    assert "Groq" not in m["cost_estimate"]["note"]


def test_cost_is_zero_for_the_mock_and_minutes_times_a_rate_for_deepgram(
    db: Session,
    sessions: sessionmaker[Session],
    store: InMemoryObjectStore,
    queue: FakeQueue,
    beep_clip: Path,
    tmp_path: Path,
) -> None:
    video = ready_video(db, store, beep_clip)
    mock_job = submit_and_run(db, sessions, store, queue, request_for(video), tmp_path)
    assert manifest_of(store, mock_job)["cost_estimate"]["total_usd"] == 0.0

    paid = MediaSettings(_env_file=None, deepgram_api_key=SecretStr("k"), stt_usd_per_minute=0.5)
    paid_job = submit_and_run(
        db, sessions, store, queue, request_for(video), tmp_path, media_settings=paid
    )
    cost = manifest_of(store, paid_job)["cost_estimate"]
    stt = next(i for i in cost["items"] if i["name"] == "stt")
    assert stt["units"] == "audio minutes"
    assert stt["quantity"] == pytest.approx(8.008 / 60, abs=1e-4)  # the source is 8.008 s
    assert cost["total_usd"] == pytest.approx(stt["quantity"] * 0.5, abs=1e-4)
    assert cost["estimated"] is True and "billed" in cost["note"]  # says where the rate came from


def test_timings_use_the_injected_clock(
    db: Session,
    sessions: sessionmaker[Session],
    store: InMemoryObjectStore,
    queue: FakeQueue,
    beep_clip: Path,
    tmp_path: Path,
) -> None:
    video = ready_video(db, store, beep_clip)
    ticks = itertools.count(0, 0.5)
    job_id = submit_and_run(
        db, sessions, store, queue, request_for(video), tmp_path, clock=lambda: next(ticks)
    )
    timings = manifest_of(store, job_id)["timings_ms"]
    for stage in ("fetch", "prepare", "render", "sync_check", "upload"):
        assert timings[stage] == 500, stage
    assert timings["total"] >= 2500
    assert "preview" not in timings


def test_rights_not_declared_is_a_warning_and_declared_rights_are_not(
    db: Session,
    sessions: sessionmaker[Session],
    store: InMemoryObjectStore,
    queue: FakeQueue,
    beep_clip: Path,
    tmp_path: Path,
) -> None:
    video = ready_video(db, store, beep_clip)
    undeclared = submit_and_run(db, sessions, store, queue, request_for(video), tmp_path)
    m = manifest_of(store, undeclared)
    assert "RIGHTS_NOT_DECLARED" in [w["code"] for w in m["warnings"]]
    assert m["rights"]["source_video"]["declared"] is False

    rights = RenderRights(source_licence="CC BY 4.0", source_consent="speaker agreed")
    declared = submit_and_run(
        db, sessions, store, queue, request_for(video, rights=rights), tmp_path
    )
    assert "RIGHTS_NOT_DECLARED" not in [
        w["code"] for w in manifest_of(store, declared)["warnings"]
    ]


def test_timeline_warnings_are_carried_into_the_manifest(
    db: Session,
    sessions: sessionmaker[Session],
    store: InMemoryObjectStore,
    queue: FakeQueue,
    beep_clip: Path,
    tmp_path: Path,
) -> None:
    from app.engine.models import TimelineWarning

    video = ready_video(db, store, beep_clip)
    timeline = timeline_for(video).model_copy(
        update={"warnings": [TimelineWarning(code="SUB_FRAME_SEGMENT_DROPPED", message="x")]}
    )
    job_id = submit_and_run(
        db, sessions, store, queue, request_for(video, timeline=timeline), tmp_path
    )
    codes = [w["code"] for w in manifest_of(store, job_id)["warnings"]]
    assert "SUB_FRAME_SEGMENT_DROPPED" in codes


# --- music: the seed ------------------------------------------------------------------------
def test_music_seed_round_trips_into_the_manifest(
    db: Session,
    sessions: sessionmaker[Session],
    store: InMemoryObjectStore,
    queue: FakeQueue,
    beep_clip: Path,
    tmp_path: Path,
) -> None:
    video = ready_video(db, store, beep_clip)
    music = Music(
        music_id="mus_0001",
        group_id="g_0001",
        asset=MusicAsset(
            uri="generated", sha256="c" * 64, licence="generated here", ai_generated=False
        ),
        placement=WholeVideoPlacement(whole_video=True),
        gain_db=-6.0,
        duck=Duck(enabled=True, depth_db=-12.0, attack_ms=20, release_ms=300),
    )
    request = request_for(
        video, timeline=timeline_for(video, music=[music]), music_seeds={"mus_0001": 42}
    )
    job_id = submit_and_run(db, sessions, store, queue, request, tmp_path)
    m = manifest_of(store, job_id)
    assert m["settings"]["music_seeds"] == {"mus_0001": 42}
    (entry,) = m["rights"]["music"]
    assert entry["music_id"] == "mus_0001" and entry["seed"] == 42
    assert entry["licence"] == "generated here"
    assert len(entry["file_sha256"]) == 64  # the sha256 of the music actually mixed in
    assert load_job(sessions, job_id).status == "done"

    again = submit_and_run(db, sessions, store, queue, request, tmp_path)
    assert manifest_of(store, again)["rights"]["music"][0]["file_sha256"] == entry["file_sha256"]


def test_music_without_a_seed_is_refused_clearly(
    db: Session,
    sessions: sessionmaker[Session],
    store: InMemoryObjectStore,
    queue: FakeQueue,
    beep_clip: Path,
    tmp_path: Path,
) -> None:
    video = ready_video(db, store, beep_clip)
    music = Music(
        music_id="mus_0001",
        group_id="g_0001",
        asset=MusicAsset(uri="uploads/x", sha256="c" * 64, licence="mine", ai_generated=False),
        placement=WholeVideoPlacement(whole_video=True),
        gain_db=0.0,
        duck=Duck(enabled=False, depth_db=0.0),
    )
    request = request_for(video, timeline=timeline_for(video, music=[music]))
    job_id = submit_and_run(db, sessions, store, queue, request, tmp_path)
    job = load_job(sessions, job_id)
    assert (job.status, job.error_code, job.retryable) == ("failed", "UNSUPPORTED", False)


# --- captions and the preview ---------------------------------------------------------------
def test_captions_are_exported_without_the_hidden_ones(
    db: Session,
    sessions: sessionmaker[Session],
    store: InMemoryObjectStore,
    queue: FakeQueue,
    beep_clip: Path,
    tmp_path: Path,
) -> None:
    video = ready_video(db, store, beep_clip)

    def caption(n: int, text: str, status: str, frames: tuple[int, int] | None) -> TimelineCaption:
        return TimelineCaption(
            caption_id=f"cap_{n:04d}",
            group_id="g_0001",
            anchor=WordAnchor(first_word="w_0001", last_word="w_0001"),
            text=text,
            style=CaptionStyle(),
            status=status,  # type: ignore[arg-type]
            out_in_frame=frames[0] if frames else None,
            out_out_frame=frames[1] if frames else None,
        )

    timeline = timeline_for(video).model_copy(
        update={
            "captions": [
                caption(1, "Welcome!", "shown", (30, 60)),
                caption(2, "Cut words", "hidden", None),
            ]
        }
    )
    job_id = submit_and_run(
        db, sessions, store, queue, request_for(video, timeline=timeline), tmp_path
    )
    for name in ("captions.srt", "captions.vtt", "captions.ass"):
        text = store.get_bytes(output_key(job_id, name)).decode()
        assert "Welcome!" in text and "Cut words" not in text, name


def test_the_preview_is_made_only_when_asked_for(
    db: Session,
    sessions: sessionmaker[Session],
    store: InMemoryObjectStore,
    queue: FakeQueue,
    beep_clip: Path,
    tmp_path: Path,
) -> None:
    video = ready_video(db, store, beep_clip)
    job_id = submit_and_run(
        db, sessions, store, queue, request_for(video, preview_720p=True), tmp_path
    )
    key = output_key(job_id, "preview_720p.mp4")
    assert store.exists(key)
    m = manifest_of(store, job_id)
    assert m["files"]["preview_720p"] == key
    assert "preview" in m["timings_ms"]
    assert store.get_bytes(key)[4:8] == b"ftyp"


# --- the sync check ends the job ------------------------------------------------------------
def test_sync_failure_ends_the_job_with_render_sync_failed(
    db: Session,
    sessions: sessionmaker[Session],
    store: InMemoryObjectStore,
    queue: FakeQueue,
    beep_clip: Path,
    tmp_path: Path,
) -> None:
    video = ready_video(db, store, beep_clip)
    # The timeline claims 2 more frames than the original has, so the file comes out 2 short.
    request = request_for(video, timeline=timeline_for(video, frames=FRAMES + 2))
    job_id = submit_and_run(db, sessions, store, queue, request, tmp_path)
    job = load_job(sessions, job_id)
    assert (job.status, job.error_code, job.retryable) == ("failed", "RENDER_SYNC_FAILED", False)
    assert not [k for k in store._objects if k.startswith("renders/")]  # nothing was published
    with sessions() as session:
        row = session.get(Video, video.video_id)
        assert row is not None and row.status == "ready"  # the upload itself is still fine


def test_exactly_one_frame_short_passes_and_is_recorded(
    db: Session,
    sessions: sessionmaker[Session],
    store: InMemoryObjectStore,
    queue: FakeQueue,
    beep_clip: Path,
    tmp_path: Path,
) -> None:
    video = ready_video(db, store, beep_clip)
    request = request_for(video, timeline=timeline_for(video, frames=FRAMES + 1))
    job_id = submit_and_run(db, sessions, store, queue, request, tmp_path)
    assert load_job(sessions, job_id).status == "done"
    sync = manifest_of(store, job_id)["sync"]
    assert sync["video_length_diff_frames"] == -1
    assert sync["length_diff_frames"] == 1.0


# --- failures -------------------------------------------------------------------------------
def test_a_missing_original_fails_with_storage_not_found(
    db: Session,
    sessions: sessionmaker[Session],
    store: InMemoryObjectStore,
    queue: FakeQueue,
    beep_clip: Path,
    tmp_path: Path,
) -> None:
    video = ready_video(db, store, beep_clip)
    del store._objects[source_key(video.sha)]
    job_id = submit_and_run(db, sessions, store, queue, request_for(video), tmp_path)
    job = load_job(sessions, job_id)
    assert (job.status, job.error_code, job.retryable) == ("failed", "STORAGE_NOT_FOUND", False)


def test_a_timeout_is_render_timeout_and_retryable(
    db: Session,
    sessions: sessionmaker[Session],
    store: InMemoryObjectStore,
    queue: FakeQueue,
    beep_clip: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def stopped(*args: object, **kwargs: object) -> None:
        raise JobTimeoutException("too slow")

    monkeypatch.setattr(render_job_module, "render", stopped)
    video = ready_video(db, store, beep_clip)
    job_id = submit_and_run(db, sessions, store, queue, request_for(video), tmp_path)
    job = load_job(sessions, job_id)
    assert (job.status, job.error_code, job.retryable) == ("failed", "RENDER_TIMEOUT", True)


def test_an_unexpected_error_is_render_internal_error_and_its_text_stays_in_the_log(
    db: Session,
    sessions: sessionmaker[Session],
    store: InMemoryObjectStore,
    queue: FakeQueue,
    beep_clip: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def broken(*args: object, **kwargs: object) -> None:
        raise RuntimeError("secret detail /srv/private/path")

    monkeypatch.setattr(render_job_module, "render", broken)
    video = ready_video(db, store, beep_clip)
    with caplog.at_level(logging.ERROR):
        job_id = submit_and_run(db, sessions, store, queue, request_for(video), tmp_path)
    job = load_job(sessions, job_id)
    assert (job.status, job.error_code, job.retryable) == (
        "failed", "RENDER_INTERNAL_ERROR", False,
    )  # fmt: skip
    assert "secret detail" in caplog.text
    assert "secret detail" not in str(job.error_code)


def test_an_unknown_job_id_is_an_error(
    sessions: sessionmaker[Session], store: InMemoryObjectStore, tmp_path: Path
) -> None:
    with pytest.raises(ValueError, match="unknown render job"):
        run_render(
            "nope", "{}", session_factory=sessions, store=store, work_dir=tmp_path,
            media_settings=MediaSettings(_env_file=None), llm_settings=LlmSettings(_env_file=None),
        )  # fmt: skip


# --- the README error table -----------------------------------------------------------------
def test_every_code_the_render_code_raises_is_in_the_readme_table() -> None:
    import re

    root = Path(__file__).parents[2]
    table = set(
        re.findall(r"^\| `([A-Z][A-Z0-9_]+)` \|", (root / "README.md").read_text(), re.MULTILINE)
    )
    wanted = {
        "RENDER_SYNC_FAILED",
        "RENDER_TIMEOUT",
        "RENDER_INTERNAL_ERROR",
        "RIGHTS_NOT_DECLARED",
    }
    assert wanted <= table
    raised: set[str] = set()
    for path in (root / "app/jobs/render.py", root / "app/media/sync_check.py"):
        raised |= set(
            re.findall(r'(?:MediaError\(\s*|code=|= )"([A-Z][A-Z0-9_]+)"', path.read_text())
        )
    assert {"RENDER_SYNC_FAILED", "UNSUPPORTED"} <= raised, (
        "the scan found too little: fix the pattern"
    )
    assert raised <= table, raised - table


# --- models as used, and the language model's cost (I9) ----------------------------------
DEEPGRAM_USED = {
    "provider": "deepgram",
    "model": "nova-2",
    "version": "2-general-nova 2024-01-06.5664",
}


def manifest_for(
    db: Session,
    sessions: sessionmaker[Session],
    store: InMemoryObjectStore,
    queue: FakeQueue,
    beep_clip: Path,
    tmp_path: Path,
    **request: Any,
) -> dict[str, Any]:
    video = ready_video(db, store, beep_clip)
    job_id = submit_and_run(db, sessions, store, queue, request_for(video, **request), tmp_path)
    return manifest_of(store, job_id)


def llm_item(m: dict[str, Any]) -> dict[str, Any]:
    return next(i for i in m["cost_estimate"]["items"] if i["name"] == "llm")


def test_manifest_names_the_speech_model_intake_really_used(
    db: Session, sessions: sessionmaker[Session], store: InMemoryObjectStore,
    queue: FakeQueue, beep_clip: Path, tmp_path: Path,
) -> None:  # fmt: skip
    m = manifest_for(db, sessions, store, queue, beep_clip, tmp_path, stt_used=DEEPGRAM_USED)
    assert m["models"]["stt"] == DEEPGRAM_USED  # not the render worker's settings (mock here)
    stt_rights = next(x for x in m["rights"]["models"] if x["kind"] == "speech-to-text")
    assert stt_rights["provider"] == "deepgram" and "deepgram" in stt_rights["licence"].lower()


def test_an_older_intake_s_speech_model_is_marked_not_recorded(
    db: Session, sessions: sessionmaker[Session], store: InMemoryObjectStore,
    queue: FakeQueue, beep_clip: Path, tmp_path: Path,
) -> None:  # fmt: skip
    m = manifest_for(db, sessions, store, queue, beep_clip, tmp_path)
    assert "not recorded" in m["models"]["stt"]["version"]


def test_llm_cost_is_each_model_s_tokens_times_its_rate(
    db: Session, sessions: sessionmaker[Session], store: InMemoryObjectStore,
    queue: FakeQueue, beep_clip: Path, tmp_path: Path,
) -> None:  # fmt: skip
    usage = {
        "openai/gpt-oss-120b": {
            "calls": 3,
            "prompt_tokens": 1_000_000,
            "completion_tokens": 100_000,
        },
        "openai/gpt-oss-20b": {"calls": 1, "prompt_tokens": 200_000, "completion_tokens": 10_000},
    }
    m = manifest_for(db, sessions, store, queue, beep_clip, tmp_path, llm_usage=usage)
    item = llm_item(m)
    # 0.15 + 0.1 * 0.60 = 0.21 for the 120b; 0.2 * 0.075 + 0.01 * 0.30 = 0.018 for the 20b
    assert item["usd"] == pytest.approx(0.228)
    assert item["calls"] == 4 and item["prompt_tokens"] == 1_200_000
    assert m["cost_estimate"]["total_usd"] == pytest.approx(0.228)  # the mock STT costs nothing
    assert m["models"]["llm"]["used"] == usage


def test_a_session_from_before_tokens_were_kept_has_a_null_llm_cost(
    db: Session, sessions: sessionmaker[Session], store: InMemoryObjectStore,
    queue: FakeQueue, beep_clip: Path, tmp_path: Path,
) -> None:  # fmt: skip
    item = llm_item(manifest_for(db, sessions, store, queue, beep_clip, tmp_path))
    assert item["usd"] is None and "not tracked" in item["note"]


def test_a_model_without_a_price_has_a_null_cost_and_says_so(
    db: Session, sessions: sessionmaker[Session], store: InMemoryObjectStore,
    queue: FakeQueue, beep_clip: Path, tmp_path: Path,
) -> None:  # fmt: skip
    usage = {"some/other-model": {"calls": 1, "prompt_tokens": 10, "completion_tokens": 1}}
    item = llm_item(manifest_for(db, sessions, store, queue, beep_clip, tmp_path, llm_usage=usage))
    assert item["usd"] is None and "some/other-model" in item["note"]


def test_a_session_whose_instructions_needed_no_model_costs_nothing(
    db: Session, sessions: sessionmaker[Session], store: InMemoryObjectStore,
    queue: FakeQueue, beep_clip: Path, tmp_path: Path,
) -> None:  # fmt: skip
    item = llm_item(manifest_for(db, sessions, store, queue, beep_clip, tmp_path, llm_usage={}))
    assert item["usd"] == 0.0 and item["calls"] == 0
