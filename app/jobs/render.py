"""Render job (M1, M5, I7, I9): timeline + original -> verified MP4, captions and a manifest.

`submit_render` is what the API will call; `run_render` is the job body with every dependency
injected, so tests call it directly; `render_job` is the RQ entry point that wires the real ones.

Stages: fetch the original -> working copy -> render (one filter graph) -> ffprobe sync check ->
upload. A render that is more than 1 frame off fails with RENDER_SYNC_FAILED and publishes
nothing. `manifest.json` is written last, so its presence means every other file is there.
The original object is only ever read.
"""

import hashlib
import json
import logging
import subprocess
import tempfile
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from fractions import Fraction
from pathlib import Path
from typing import Any, Literal

from pydantic import Field
from rq.timeouts import JobTimeoutException
from sqlalchemy.orm import Session, sessionmaker

from app.db import Job, Video, get_session_factory
from app.engine.hashing import timeline_hash
from app.engine.models import Strict, Timeline
from app.jobs.errors import ServiceError
from app.jobs.intake import Queue, add_callback, enqueue_callback, queue_kwargs
from app.logs import bind, configure_logging
from app.media.captions import to_ass, to_srt, to_vtt
from app.media.config import MediaSettings
from app.media.errors import MediaError
from app.media.music import SAMPLE_RATE as MUSIC_RATE
from app.media.music import write_music_wav
from app.media.normalise import make_cfr_copy, needs_alignment, snap_fps
from app.media.probe import probe
from app.media.render import (
    AUDIO_CODEC,
    VIDEO_CODEC,
    VIDEO_CRF,
    VIDEO_PRESET,
    render,
    render_preview,
)
from app.media.sync_check import SyncReport, check
from app.parser.config import LlmSettings
from app.storage import get_store
from app.storage.base import ObjectStore, StorageError
from app.storage.sources import source_key

log = logging.getLogger(__name__)

INTERNAL_ERROR = "RENDER_INTERNAL_ERROR"
TIMEOUT_ERROR = "RENDER_TIMEOUT"
RIGHTS_NOT_DECLARED = "RIGHTS_NOT_DECLARED"
_RETRYABLE_STORAGE = {"STORAGE_UNAVAILABLE"}

MANIFEST_SCHEMA = "render-manifest/1"
COST_NOTE = (
    "Estimate only. The speech-to-text rate is a setting (STT_USD_PER_MINUTE): the default is the "
    "per-minute charge our own nova-2 request was billed on 2026-10-18, which equals the "
    "pre-recorded Nova-3 monolingual rate on deepgram.com/pricing. Language-model tokens are the "
    "ones Groq reported for this session's instructions (cached and rule-answered ones cost "
    "nothing), priced with LLM_USD_PER_MTOK from Groq's model pages (2026-10-19)."
)
FFMPEG_LICENCE = "LGPL-2.1+; GPL-2+ when built with GPL components (Debian's build)"
GROQ_LICENCE = (
    "Model weights: Apache-2.0 (openai/gpt-oss family). API use: Groq Services Agreement "
    "(https://console.groq.com/docs/legal/services-agreement)"
)
DEEPGRAM_LICENCE = (
    "Commercial service, not open source (https://deepgram.com/terms): we keep ownership of our "
    "content and its output; training on submitted content is opted out per request"
)
MOCK_LICENCE = "none: the mock adapter replays saved fixtures and no model ran"


class RenderRights(Strict):
    """What the caller says about the source video. Both None = nothing was declared."""

    source_licence: str | None = None
    source_consent: str | None = None


class RenderRequest(Strict):
    """Everything a render needs. The timeline is passed in whole: there is no stored session yet."""

    video_id: str
    timeline: Timeline
    preset: Literal["social", "podcast"] = "podcast"
    # music_id -> seed; the Timeline does not carry the seed
    music_seeds: dict[str, int] = Field(default_factory=dict)
    # output frames of anchor-placed music
    music_spans: dict[str, tuple[int, int]] = Field(default_factory=dict)
    rights: RenderRights = Field(default_factory=RenderRights)
    preview_720p: bool = False
    # What was really used (I9). None = not recorded: an intake or a session from before this.
    stt_used: dict[str, str] | None = None  # provider, model, version, as intake recorded them
    llm_usage: dict[str, dict[str, int]] | None = None  # model -> calls and tokens, per session


def output_key(job_id: str, name: str) -> str:
    return f"renders/{job_id}/{name}"


def submit_render(
    session: Session,
    request: RenderRequest,
    queue: Queue,
    *,
    job_timeout_s: int | None = None,
    callback_url: str | None = None,
) -> str:
    """Check the request against the stored video, record a job and queue it. -> job_id."""
    video = session.get(Video, request.video_id)
    if video is None:
        raise ServiceError(
            "NOT_FOUND", "No such video", {"resource": "video", "id": request.video_id}
        )
    if video.status != "ready":
        raise ServiceError(
            "VIDEO_NOT_READY", "The video is still being processed", {"video_id": video.id}
        )
    if request.timeline.source.sha256 != video.sha256:
        raise ServiceError(
            "TIMELINE_SOURCE_MISMATCH",
            "The timeline was made from a different original than this video",
            {"video_id": video.id},
        )

    job = Job(id=str(uuid.uuid4()), kind="render", video_id=video.id)
    session.add(job)
    add_callback(session, job.id, callback_url)
    session.commit()  # the worker must be able to find the row
    timeout = job_timeout_s or MediaSettings().render_job_timeout_s
    queued = queue.enqueue(render_job, job.id, request.model_dump_json(), **queue_kwargs(timeout))
    if callback_url:
        enqueue_callback(queue, job.id, after=queued)
    return job.id


# ---------------------------------------------------------------------------------------------
def read_ffmpeg_version(timeout_s: int = 30) -> str:
    try:
        done = subprocess.run(
            ["ffmpeg", "-version"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        raise MediaError("MEDIA_TOOL_FAILED", "ffmpeg is missing or too slow", True) from None
    first = done.stdout.splitlines()[0] if done.stdout else ""
    return first.split(" Copyright")[0].strip() or "ffmpeg version unknown"


def _classify(error: Exception) -> tuple[str, bool]:
    if isinstance(error, JobTimeoutException):
        return TIMEOUT_ERROR, True
    if isinstance(error, MediaError):
        return error.code, error.retryable
    if isinstance(error, StorageError):
        return error.code, error.code in _RETRYABLE_STORAGE
    return INTERNAL_ERROR, False  # unknown: never echo its message into the job row


def _advance(session: Session, job: Job, progress: int) -> None:
    job.status, job.progress = "running", progress
    session.commit()


def _ms(seconds: float) -> int:
    return int(seconds * 1000 + 0.5)


@contextmanager
def _timed(timings: dict[str, int], name: str, clock: Callable[[], float]) -> Iterator[None]:
    start = clock()
    yield
    timings[name] = _ms(clock() - start)


def _working_copy(
    original: Path, scratch: Path, timeout_s: int
) -> tuple[Path, int, list[dict[str, str]]]:
    """The file frames are counted on, and the audio shift intake applied to it.

    Same rules as `normalise.normalise`: a variable-rate original gets the constant-rate copy,
    and audio that starts a frame or more from the picture is shifted onto the video clock.
    """
    warnings: list[dict[str, str]] = []
    info = probe(original, timeout_s)
    working, clock = original, info
    if info.is_vfr:
        working = make_cfr_copy(
            original, scratch / "working.cfr.mp4", snap_fps(info.fps), timeout_s
        )
        clock = probe(working, timeout_s)
        warnings.append({"code": "VFR_NORMALISED", "message": "a constant-rate copy was rendered"})
    offset = clock.audio_offset_ms if needs_alignment(clock.audio_offset_ms, clock.fps) else 0
    if offset:
        warnings.append({"code": "AUDIO_OFFSET_ALIGNED", "message": "audio shifted onto the video"})
    return working, offset, warnings


def _provider(configured: str, key: str, real: str) -> str:
    """Which adapter is in use: the named one, else `real` when a key is set, else the mock."""
    return configured.strip().lower() or (real if key else "mock")


def _models(
    request: RenderRequest, media: MediaSettings, llm: LlmSettings, ffmpeg_version: str
) -> dict[str, Any]:
    stt_key = media.deepgram_api_key.get_secret_value()
    llm_key = llm.groq_api_key.get_secret_value().strip()
    chat = _provider(llm.llm_provider, llm_key, "groq")
    stt = request.stt_used or {  # what intake used; else this worker's settings, marked as such
        "provider": _provider(media.stt_provider, stt_key, "deepgram"),
        "model": media.stt_model,
        "version": f"{media.stt_model} (not recorded at intake: the worker's setting)",
    }
    return {
        "stt": dict(stt),
        "llm": {
            "provider": chat,
            "model": llm.llm_model,
            "fallback_model": llm.llm_fallback_model,
            # Groq names a model by its id only; the id is the version it serves
            "version": llm.llm_model,
            "used": request.llm_usage,  # model -> calls and tokens this session's edits used
        },
        "embeddings": {"provider": None, "model": None, "reason": "not used before Task 7.1"},
        "ffmpeg": {"version": ffmpeg_version},
    }


def _model_licences(models: dict[str, Any]) -> list[dict[str, str]]:
    stt, llm = models["stt"], models["llm"]
    return [
        {
            "name": stt["model"],
            "kind": "speech-to-text",
            "provider": stt["provider"],
            "licence": DEEPGRAM_LICENCE if stt["provider"] == "deepgram" else MOCK_LICENCE,
        },
        {
            "name": llm["model"],
            "kind": "language model (instruction parser)",
            "provider": llm["provider"],
            "licence": GROQ_LICENCE if llm["provider"] == "groq" else MOCK_LICENCE,
        },
        {
            "name": llm["fallback_model"],
            "kind": "language model (fallback)",
            "provider": llm["provider"],
            "licence": GROQ_LICENCE if llm["provider"] == "groq" else MOCK_LICENCE,
        },
        {"name": "ffmpeg", "kind": "media tool", "provider": "local", "licence": FFMPEG_LICENCE},
    ]


def _llm_cost(
    usage: dict[str, dict[str, int]] | None, prices: dict[str, tuple[float, float]]
) -> dict[str, Any]:
    """The session's language-model tokens times each model's rate (USD per million tokens)."""
    if usage is None:
        return {
            "name": "llm",
            "usd": None,
            "note": "not tracked: the session predates token counts",
        }
    calls = sum(u.get("calls", 0) for u in usage.values())
    given = sum(u.get("prompt_tokens", 0) for u in usage.values())
    taken = sum(u.get("completion_tokens", 0) for u in usage.values())
    item: dict[str, Any] = {
        "name": "llm",
        "units": "tokens",
        "calls": calls,
        "prompt_tokens": given,
        "completion_tokens": taken,
        "rates_usd_per_mtok": {m: list(prices[m]) for m in usage if m in prices},
    }
    unpriced = sorted(m for m in usage if m not in prices)
    if unpriced:
        item["usd"] = None
        item["note"] = f"no price set for {', '.join(unpriced)} (LLM_USD_PER_MTOK)"
        return item
    usd = sum(
        (u.get("prompt_tokens", 0) * prices[m][0] + u.get("completion_tokens", 0) * prices[m][1])
        / 1_000_000
        for m, u in usage.items()
    )
    item["usd"] = round(usd, 6)
    return item


def _cost(
    timeline: Timeline,
    media: MediaSettings,
    stt_provider: str,
    usage: dict[str, dict[str, int]] | None,
    prices: dict[str, tuple[float, float]],
) -> dict[str, Any]:
    minutes = float(Fraction(timeline.source.duration_ms, 60_000))
    paid = stt_provider == "deepgram"
    stt_usd = minutes * media.stt_usd_per_minute if paid else 0.0
    items: list[dict[str, Any]] = [
        {
            "name": "stt",
            "units": "audio minutes",
            "quantity": round(minutes, 6),
            "rate_usd": media.stt_usd_per_minute if paid else 0.0,
            "usd": round(stt_usd, 6),
        },
        {"name": "render", "usd": 0.0, "note": "runs on our own machine"},
        _llm_cost(usage, prices),
    ]
    total = sum(i["usd"] for i in items if i["usd"] is not None)
    return {
        "currency": "USD",
        "estimated": True,
        "items": items,
        "total_usd": round(total, 6),
        "note": COST_NOTE,
    }


def build_manifest(
    *,
    job_id: str,
    request: RenderRequest,
    output: dict[str, Any],
    files: dict[str, str],
    report: SyncReport,
    timings: dict[str, int],
    warnings: list[dict[str, Any]],
    music_files: list[dict[str, Any]],
    media: MediaSettings,
    llm: LlmSettings,
    ffmpeg_version: str,
) -> dict[str, Any]:
    timeline = request.timeline
    models = _models(request, media, llm, ffmpeg_version)
    rights = request.rights
    declared = rights.source_licence is not None and rights.source_consent is not None
    all_warnings = [w.model_dump(mode="json") for w in timeline.warnings] + warnings
    if not declared:
        all_warnings.append(
            {
                "code": RIGHTS_NOT_DECLARED,
                "message": "The source video's licence or consent was not declared for this render.",
            }
        )
    return {
        "schema": MANIFEST_SCHEMA,
        "job_id": job_id,
        "video_id": request.video_id,
        "timeline_hash": timeline_hash(timeline),
        "applied_groups": list(timeline.applied_groups),
        "output": output,
        "files": files,
        "models": models,
        "settings": {
            "preset": request.preset,
            "video": {
                "codec": VIDEO_CODEC,
                "preset": VIDEO_PRESET,
                "crf": VIDEO_CRF,
                "pix_fmt": "yuv420p",
            },
            "audio": {"codec": AUDIO_CODEC, "effects_sample_rate": MUSIC_RATE},
            "music_seeds": dict(request.music_seeds),
            "preview_720p": request.preview_720p,
        },
        "timings_ms": timings,
        "cost_estimate": _cost(
            timeline, media, models["stt"]["provider"], request.llm_usage, llm.prices()
        ),
        "warnings": all_warnings,
        "rights": {
            "source_video": {
                "licence": rights.source_licence,
                "consent": rights.source_consent,
                "declared": declared,
            },
            "music": music_files,
            "models": _model_licences(models),
        },
        "sync": report.as_manifest(),
    }


# ---------------------------------------------------------------------------------------------
def _make_music(
    request: RenderRequest, scratch: Path
) -> tuple[dict[str, Path], list[dict[str, Any]]]:
    """Write each track's audio from its seed. Returns the files and their rights entries."""
    timeline = request.timeline
    fps = Fraction(timeline.source.fps.num, timeline.source.fps.den)
    samples = -(-timeline.duration.out_frames * fps.denominator * MUSIC_RATE // fps.numerator)
    files: dict[str, Path] = {}
    entries: list[dict[str, Any]] = []
    for music in timeline.music:
        seed = request.music_seeds.get(music.music_id)
        if seed is None:
            raise MediaError(
                "UNSUPPORTED",
                "Uploaded music is not supported yet: give the music a seed to generate it",
                False,
            )
        path = scratch / f"{music.music_id}.wav"
        files[music.music_id] = path
        entries.append(
            {
                "music_id": music.music_id,
                "seed": seed,
                "licence": music.asset.licence,
                "ai_generated": music.asset.ai_generated,
                "asset_sha256": music.asset.sha256,
                "file_sha256": write_music_wav(path, seed, samples),
            }
        )
    return files, entries


def _run_stages(
    session: Session,
    job: Job,
    video: Video,
    request_json: str,
    store: ObjectStore,
    work_dir: Path,
    media: MediaSettings,
    llm: LlmSettings,
    clock: Callable[[], float],
    ffmpeg_version: Callable[[], str],
) -> None:
    request = RenderRequest.model_validate_json(request_json)
    timeline = request.timeline
    timeout = media.media_tool_timeout_s
    timings: dict[str, int] = {}
    warnings: list[dict[str, Any]] = []
    started = clock()

    with tempfile.TemporaryDirectory(dir=work_dir) as tmp:
        scratch = Path(tmp)

        with _timed(timings, "fetch", clock):
            original = scratch / "original"
            original.write_bytes(store.get_bytes(source_key(video.sha256)))
        _advance(session, job, 10)

        with _timed(timings, "prepare", clock):
            working, audio_offset_ms, found = _working_copy(original, scratch, timeout)
            warnings += found
        _advance(session, job, 25)

        with _timed(timings, "render", clock):
            music_wavs, music_entries = _make_music(request, scratch)
            captions = to_ass(timeline, request.preset)
            warnings += [w.model_dump(mode="json") for w in captions.warnings]
            ass_path = scratch / "captions.ass"
            ass_path.write_text(captions.text)
            out_path = scratch / "output.mp4"
            render(
                timeline,
                working,
                out_path,
                audio_offset_ms=audio_offset_ms,
                ass_path=ass_path,
                music_files=music_wavs,
                music_spans=request.music_spans,
                timeout_s=timeout,
            )
        _advance(session, job, 70)

        with _timed(timings, "sync_check", clock):
            report = check(out_path, timeline, timeout)  # raises RENDER_SYNC_FAILED
        _advance(session, job, 80)

        preview_path: Path | None = None
        if request.preview_720p:
            with _timed(timings, "preview", clock):
                preview_path = render_preview(
                    out_path, scratch / "preview_720p.mp4", timeout_s=timeout
                )

        with _timed(timings, "upload", clock):
            data = out_path.read_bytes()
            keys = {
                "output": output_key(job.id, "output.mp4"),
                "captions_srt": output_key(job.id, "captions.srt"),
                "captions_vtt": output_key(job.id, "captions.vtt"),
                "captions_ass": output_key(job.id, "captions.ass"),
            }
            store.put_bytes(keys["output"], data)
            store.put_bytes(keys["captions_srt"], to_srt(timeline).encode())
            store.put_bytes(keys["captions_vtt"], to_vtt(timeline).encode())
            store.put_bytes(keys["captions_ass"], captions.text.encode())
            if preview_path is not None:
                keys["preview_720p"] = output_key(job.id, "preview_720p.mp4")
                store.put_bytes(keys["preview_720p"], preview_path.read_bytes())
        _advance(session, job, 95)

        timings["total"] = _ms(clock() - started)
        manifest = build_manifest(
            job_id=job.id,
            request=request,
            output={
                "key": keys["output"],
                "sha256": hashlib.sha256(data).hexdigest(),
                "bytes": len(data),
                "frames": timeline.duration.out_frames,
            },
            files={k: v for k, v in keys.items() if k != "output"},
            report=report,
            timings=timings,
            warnings=warnings,
            music_files=music_entries,
            media=media,
            llm=llm,
            ffmpeg_version=ffmpeg_version(),
        )
        text = json.dumps(manifest, indent=2, sort_keys=True, ensure_ascii=False)
        store.put_bytes(
            output_key(job.id, "manifest.json"), text.encode()
        )  # last: marks "complete"
        job.status, job.progress = "done", 100
        session.commit()


def run_render(
    job_id: str,
    request_json: str,
    *,
    session_factory: "sessionmaker[Session]",
    store: ObjectStore,
    work_dir: Path,
    media_settings: MediaSettings | None = None,
    llm_settings: LlmSettings | None = None,
    clock: Callable[[], float] = time.monotonic,
    ffmpeg_version: Callable[[], str] = read_ffmpeg_version,
    correlation_id: str | None = None,
) -> None:
    with bind(correlation_id=correlation_id, job_id=job_id), session_factory() as session:
        job = session.get(Job, job_id)
        if job is None or job.video_id is None:
            raise ValueError(f"unknown render job {job_id!r}")
        video = session.get(Video, job.video_id)
        assert video is not None
        try:
            _run_stages(
                session,
                job,
                video,
                request_json,
                store,
                work_dir,
                media_settings or MediaSettings(),
                llm_settings or LlmSettings(),
                clock,
                ffmpeg_version,
            )
        except Exception as error:
            code, retryable = _classify(error)
            if isinstance(error, MediaError | StorageError | JobTimeoutException):
                log.warning("render job %s failed: %s (retryable=%s)", job_id, code, retryable)
            else:  # the job row keeps only the code, so the cause must be kept here
                log.exception("render job %s failed: %s", job_id, code)
            session.rollback()
            # A failed render says nothing against the upload itself: the video stays ready.
            job.status, job.error_code, job.retryable = "failed", code, retryable
            session.commit()


def render_job(job_id: str, request_json: str, correlation_id: str | None = None) -> None:
    """RQ entry point."""
    configure_logging()
    run_render(
        job_id,
        request_json,
        correlation_id=correlation_id,
        session_factory=get_session_factory(),
        store=get_store(),
        work_dir=Path(tempfile.gettempdir()),
    )
