"""Editing sessions for the API: load the saved state, call the engine, save the next state.

The engine is pure, so a session is only its `SessionState` saved as JSON between instructions
(table `sessions`). Nothing derived is stored: the timeline is a replay of the history on the
untouched original, so it can never disagree with the history. The routes call these functions
and add no logic of their own.
"""

import uuid
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from app.db import SessionRecord, TranscriptRecord, Video
from app.engine.apply import Deps, SessionState, apply_instruction
from app.engine.history import History, enabled_groups
from app.engine.models import (
    Answer,
    OpMusic,
    PendingQuestion,
    Rational,
    SentenceView,
    Source,
    Timeline,
    TimelineWarning,
    TranscriptView,
    WordView,
)
from app.engine.replay import replay
from app.jobs.errors import ServiceError
from app.jobs.intake import has_edit_facts
from app.jobs.render import RenderRequest, RenderRights
from app.media.config import MediaSettings
from app.media.data_warnings import scan
from app.media.embed import Embedder, embed_sentences, shortlist
from app.media.sentences import segment_sentences, sentence_text
from app.media.transcript import Transcript, Word
from app.parser.llm import UsageMeter, add_usage


# ---------------- the state as JSON ----------------
def state_to_json(state: SessionState) -> dict[str, Any]:
    return {
        "source": state.source.model_dump(mode="json"),
        "transcript_sha256": state.transcript_sha256,
        "view": state.view.model_dump(mode="json"),
        "history": state.history.model_dump(mode="json"),
        "pending": None if state.pending is None else state.pending.model_dump(mode="json"),
    }


def state_from_json(document: dict[str, Any]) -> SessionState:
    pending = document["pending"]
    return SessionState(
        source=Source.model_validate(document["source"]),
        transcript_sha256=document["transcript_sha256"],
        view=TranscriptView.model_validate(document["view"]),
        history=History.model_validate(document["history"]),
        pending=None if pending is None else PendingQuestion.model_validate(pending),
    )


# ---------------- starting a session ----------------
def _not_ready(video_id: str, why: str) -> ServiceError:
    return ServiceError("VIDEO_NOT_READY", why, {"video_id": video_id})


def view_of(transcript: Transcript, settings: MediaSettings) -> TranscriptView:
    """What the engine sees of a transcript: ids, times, labels, sentences, and the findings
    about its data (O1b, O1d) under the configured rules. Reading only: no word changes."""
    index = segment_sentences(transcript.words, settings.sentence_rules())
    return TranscriptView(
        sha256=transcript.sha256(),
        words=tuple(
            WordView(
                word_id=w.id, text=w.text, start_ms=w.start_ms, end_ms=w.end_ms, speaker=w.speaker
            )
            for w in transcript.words
        ),
        sentences=tuple(
            SentenceView(
                sentence_id=s.id,
                first_word=s.first_word,
                last_word=s.last_word,
                start_ms=s.start_ms,
                end_ms=s.end_ms,
                text=sentence_text(transcript, s),
            )
            for s in index.sentences
        ),
        data_warnings=tuple(
            TimelineWarning(code=w.code, message=w.message, word_ids=list(w.word_ids))
            for w in scan(transcript, settings.data_rules())
        ),
    )


def _initial_state(video: Video, record: TranscriptRecord) -> SessionState:
    document = record.json
    if not has_edit_facts(video, document):
        # intake ran before the probe facts were kept: the same upload again fills them in
        raise _not_ready(video.id, "This video was processed by an older version: upload it again")
    probe = document["probe"]
    words = tuple(
        Word(
            id=w["id"],
            text=w["text"],
            start_ms=w["start_ms"],
            end_ms=w["end_ms"],
            confidence=w["confidence"],
            speaker=w["speaker"],
        )
        for w in document["words"]
    )
    # a record from before overlaps were kept has none to report
    overlaps = tuple((a, b, ms) for a, b, ms in document.get("overlaps", []))
    view = view_of(Transcript(words, overlaps=overlaps), MediaSettings())
    source = Source(
        source_id=f"src_{video.sha256[:16]}",
        sha256=video.sha256,
        duration_ms=video.duration_ms,
        fps=Rational(num=video.fps_num, den=video.fps_den),
        width=probe["width"],
        height=probe["height"],
        has_audio=probe["has_audio"],
        vfr_normalised="VFR_NORMALISED" in document["warnings"],
    )
    return SessionState(
        source=source,
        transcript_sha256=view.sha256,
        view=view,
        history=History(),
        pending=None,
    )


def create_session(db: Session, video_id: str) -> str:
    video = db.get(Video, video_id)
    if video is None:
        raise ServiceError("NOT_FOUND", "No such video", {"resource": "video", "id": video_id})
    record = db.get(TranscriptRecord, video_id)
    if video.status != "ready" or record is None:
        raise _not_ready(video_id, "The video is still being processed")
    session_id = str(uuid.uuid4())
    db.add(
        SessionRecord(
            id=session_id,
            video_id=video_id,
            # llm_usage sits beside the engine's state: the tokens its instructions used (I9)
            state={**state_to_json(_initial_state(video, record)), "llm_usage": {}},
        )
    )
    db.commit()
    return session_id


def data_warnings(db: Session, session_id: str) -> list[TimelineWarning]:
    """Every finding about the session's transcript data, as the session started with them."""
    _, state = _load(db, session_id)
    return list(state.view.data_warnings)


# ---------------- using a session ----------------
def _not_found(session_id: str) -> ServiceError:
    return ServiceError("NOT_FOUND", "No such session", {"resource": "session", "id": session_id})


def require_session(db: Session, session_id: str) -> SessionRecord:
    """The session's row, or NOT_FOUND. Cheap: it does not parse the saved state."""
    record = db.get(SessionRecord, session_id)
    if record is None:
        raise _not_found(session_id)
    return record


def _load(
    db: Session, session_id: str, *, lock: bool = False
) -> tuple[SessionRecord, SessionState]:
    record = db.get(SessionRecord, session_id, with_for_update=lock)
    if record is None:
        raise _not_found(session_id)
    return record, state_from_json(record.state)


def run_instruction(
    sessions: "sessionmaker[Session]",
    session_id: str,
    instruction: str,
    deps: Deps,
    *,
    usage: UsageMeter | None = None,
    embedder: Embedder | None = None,
) -> Answer:
    """One instruction in, one Answer out. The row is locked while the engine runs, so two
    instructions for one session queue up instead of overwriting each other's history.

    The tokens `usage` counted are added to the session's running total. A session from before
    tokens were kept has no total and gets none: a partial count would understate its cost."""
    with sessions() as db:
        record, state = _load(db, session_id, lock=True)
        if embedder is not None:
            stored = _embeddings(db, record.video_id, embedder, state)
            deps = replace(deps, topic_scores=topic_scorer(stored, embedder, state))
        answer, next_state = apply_instruction(state, instruction, deps)
        saved = state_to_json(next_state)
        if "llm_usage" in record.state:
            spent = usage.by_model if usage is not None else {}
            saved["llm_usage"] = add_usage(record.state["llm_usage"], spent)
        record.state = saved
        db.commit()
        return answer


def _embeddings(db: Session, video_id: str, embedder: Embedder, state: SessionState) -> Any:
    """The vectors intake stored. A video ingested before them (or by another model) gets them
    now, from the words it already has: no second speech-to-text call."""
    transcript = db.get(TranscriptRecord, video_id)
    if transcript is None:
        return None
    stored = transcript.json.get("embeddings")
    if isinstance(stored, dict) and stored.get("model") == embedder.model:
        return stored
    current = [(s.sentence_id, s.text) for s in state.view.sentences]
    stored = embed_sentences(embedder, current)
    transcript.json = {**transcript.json, "embeddings": stored}  # a new dict, so it is saved
    return stored


def topic_scorer(
    stored: Any, embedder: Embedder, state: SessionState
) -> Callable[[str], dict[str, float]] | None:
    """Query -> every sentence's similarity (A2c), from the vectors intake stored. None when
    there are none or another model made them: the engine then asks the decider, as before.

    Every sentence, not a top 10: "everything the guest says about X" filters by speaker after
    scoring, and a top 10 full of the host's sentences would hide the guest's (A4). The resolver
    applies the floor and caps what a question lists (TOPIC_OPTIONS_MAX)."""
    if not isinstance(stored, dict) or stored.get("model") != embedder.model:
        return None
    current = [(s.sentence_id, s.text) for s in state.view.sentences]
    return lambda query: shortlist(embedder, stored, query, current, top_k=len(current))


def _timeline(state: SessionState) -> Timeline:
    # the same three lines as apply._replay: the timeline served is the one the Answer hashed
    words = {w.word_id: (w.start_ms, w.end_ms) for w in state.view.words}
    order = [w.word_id for w in state.view.words]
    return replay(
        state.source, state.transcript_sha256, words, order, enabled_groups(state.history)
    )


def get_timeline(db: Session, session_id: str) -> Timeline:
    return _timeline(_load(db, session_id)[1])


def get_history(db: Session, session_id: str) -> History:
    return _load(db, session_id)[1].history


def render_request_for(
    db: Session, session_id: str, preset: str, preview_720p: bool, rights: RenderRights
) -> RenderRequest:
    record, state = _load(db, session_id)
    timeline = _timeline(state)
    # replay lists music in the order of the enabled groups and their ops; the seed lives only
    # on the op (the Timeline has no field for it), so pair them up in that same order
    ops = [
        op
        for group in sorted(enabled_groups(state.history), key=lambda g: g.seq)
        for op in group.ops
        if isinstance(op, OpMusic)
    ]
    seeds = {
        music.music_id: op.generated_seed
        for music, op in zip(timeline.music, ops, strict=True)
        if op.generated_seed is not None
    }
    return RenderRequest.model_validate(
        {
            "video_id": record.video_id,
            "timeline": timeline,
            "preset": preset,
            "music_seeds": seeds,
            "preview_720p": preview_720p,
            "rights": rights,
            # what was really used (I9): None means not recorded (an older intake or session)
            "stt_used": _stt_used(db, record.video_id),
            "llm_usage": record.state.get("llm_usage"),
        }
    )


def _stt_used(db: Session, video_id: str) -> dict[str, str] | None:
    transcript = db.get(TranscriptRecord, video_id)
    found = None if transcript is None else transcript.json.get("stt")
    return found if isinstance(found, dict) else None
