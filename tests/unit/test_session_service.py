"""Sessions as the API uses them (I2): state in Postgres as JSON, the engine called unchanged.

The engine is pure, so a session is only its SessionState saved between instructions. These tests
pin what is saved, that it survives a JSON round trip, and that the service adds no logic of its
own: the Answer and the timeline hash are the engine's.
"""

import json
from pathlib import Path

import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.db import SessionRecord, Video, init_db, make_engine
from app.engine.apply import SessionState
from app.engine.hashing import timeline_hash
from app.engine.history import History, add_group
from app.engine.models import OpMusic, Option, ParseResult, PendingQuestion, Provenance
from app.jobs.render import RenderRights
from app.jobs.sessions import (
    ServiceError,
    create_session,
    get_history,
    get_timeline,
    render_request_for,
    run_instruction,
    state_from_json,
    state_to_json,
)
from app.media.stt import MockSTT
from tests.fixtures.api import DEEPGRAM_SAMPLE, SHA, mock_deps, seed_ready_video


@pytest.fixture
def engine() -> Engine:
    engine = make_engine("sqlite://")
    init_db(engine)
    return engine


@pytest.fixture
def sessions(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(engine, expire_on_commit=False)


@pytest.fixture
def video_id(sessions: sessionmaker[Session]) -> str:
    return seed_ready_video(sessions)


def new_session(sessions: sessionmaker[Session], video_id: str) -> str:
    with sessions() as db:
        return create_session(db, video_id)


def load_state(sessions: sessionmaker[Session], session_id: str) -> SessionState:
    with sessions() as db:
        record = db.get(SessionRecord, session_id)
        assert record is not None
        return state_from_json(record.state)


# --- creating a session ---------------------------------------------------------------------


def test_a_new_session_holds_the_video_facts_and_an_empty_history(
    sessions: sessionmaker[Session], video_id: str
) -> None:
    state = load_state(sessions, new_session(sessions, video_id))

    assert state.source.sha256 == SHA
    assert (state.source.fps.num, state.source.fps.den) == (30000, 1001)
    assert (state.source.width, state.source.height) == (1280, 720)
    assert state.source.duration_ms == 30_000
    assert state.source.has_audio is True
    assert state.history == History()
    assert state.pending is None
    assert len(state.view.words) == 31
    assert state.view.sentences  # built by our own segmentation, not by the STT provider


def test_the_transcript_identity_is_the_transcript_hash(
    sessions: sessionmaker[Session], video_id: str
) -> None:
    expected = MockSTT(DEEPGRAM_SAMPLE).transcribe(Path("x.wav")).sha256()

    state = load_state(sessions, new_session(sessions, video_id))

    assert state.transcript_sha256 == expected == state.view.sha256
    assert len(expected) == 64


def test_an_unknown_video_is_not_found(sessions: sessionmaker[Session]) -> None:
    with sessions() as db, pytest.raises(ServiceError) as raised:
        create_session(db, "v_missing")

    assert raised.value.code == "NOT_FOUND"


def test_a_video_that_is_not_ready_cannot_start_a_session(
    sessions: sessionmaker[Session], video_id: str
) -> None:
    with sessions() as db:
        video = db.get(Video, video_id)
        assert video is not None
        video.status = "pending"
        db.commit()
        with pytest.raises(ServiceError) as raised:
            create_session(db, video_id)

    assert raised.value.code == "VIDEO_NOT_READY"


def test_a_video_taken_before_probe_facts_were_kept_must_be_uploaded_again(
    sessions: sessionmaker[Session],
) -> None:
    old = seed_ready_video(sessions, sha="cd" * 32, with_probe=False)

    with sessions() as db, pytest.raises(ServiceError) as raised:
        create_session(db, old)

    assert raised.value.code == "VIDEO_NOT_READY"


# --- the state survives JSON ----------------------------------------------------------------


def test_state_round_trips_through_json_with_a_pending_question_and_int_keys(
    sessions: sessionmaker[Session], video_id: str
) -> None:
    base = load_state(sessions, new_session(sessions, video_id))
    pending = PendingQuestion(
        question="Which one?",
        options=[Option(option_id="o1", label="first"), Option(option_id="o2", label="second")],
        instruction="cut the pricing part",
        parse=ParseResult.model_validate(
            {"intents": [{"op": "cut", "target": {"kind": "time", "time_text": "the intro"}}]}
        ),
        choices={0: "o1"},  # JSON object keys are strings: they must come back as ints
        part_index=1,
        asked=1,
        timeline_hash="0" * 64,
        kind="pick_one",
    )
    state = SessionState(
        source=base.source,
        transcript_sha256=base.transcript_sha256,
        view=base.view,
        history=add_group(History(), "cut", []),
        pending=pending,
    )

    text = json.dumps(state_to_json(state))  # what Postgres actually stores
    restored = state_from_json(json.loads(text))

    assert restored == state
    assert restored.pending is not None and restored.pending.choices == {0: "o1"}


# --- instructions ---------------------------------------------------------------------------


def test_two_instructions_are_applied_in_order_and_saved(
    sessions: sessionmaker[Session], video_id: str
) -> None:
    session_id = new_session(sessions, video_id)
    deps = mock_deps()

    first = run_instruction(sessions, session_id, "Cut the first 10 seconds", deps)
    second = run_instruction(sessions, session_id, "Make it 3x faster", deps)

    assert (first.status, second.status) == ("applied", "applied")
    with sessions() as db:
        history = get_history(db, session_id)
    assert [g.instruction for g in history.groups] == [
        "Cut the first 10 seconds",
        "Make it 3x faster",
    ]
    assert [g.seq for g in history.groups] == [1, 2]


def test_the_answer_hash_is_the_hash_of_the_timeline_the_api_serves(
    sessions: sessionmaker[Session], video_id: str
) -> None:
    session_id = new_session(sessions, video_id)

    answer = run_instruction(sessions, session_id, "Cut the first 10 seconds", mock_deps())

    with sessions() as db:
        timeline = get_timeline(db, session_id)
    assert answer.timeline_hash == timeline_hash(timeline)
    assert answer.time_policy == "current_output"  # M7: every answer states its policy
    assert timeline.duration.out_frames < 900  # 30 s at 29.97 fps is 899 frames: 10 s are gone


def test_a_rejected_instruction_leaves_the_saved_history_alone(
    sessions: sessionmaker[Session], video_id: str
) -> None:
    session_id = new_session(sessions, video_id)
    run_instruction(sessions, session_id, "Cut the first 10 seconds", mock_deps())
    before = load_state(sessions, session_id).history

    answer = run_instruction(sessions, session_id, "What is the weather today?", mock_deps())

    assert answer.status == "rejected" and answer.code == "NOT_AN_EDIT"
    assert load_state(sessions, session_id).history == before


def test_undo_switches_a_group_off_and_keeps_it(
    sessions: sessionmaker[Session], video_id: str
) -> None:
    session_id = new_session(sessions, video_id)
    run_instruction(sessions, session_id, "Cut the first 10 seconds", mock_deps())

    answer = run_instruction(sessions, session_id, "undo", mock_deps())

    assert answer.status == "applied" and answer.action == "undo"
    with sessions() as db:
        history = get_history(db, session_id)
    assert [g.enabled for g in history.groups] == [False]  # M6: toggled, never deleted


def test_instructing_an_unknown_session_is_not_found(sessions: sessionmaker[Session]) -> None:
    with pytest.raises(ServiceError) as raised:
        run_instruction(sessions, "nope", "undo", mock_deps())

    assert raised.value.code == "NOT_FOUND"


def test_reading_an_unknown_session_is_not_found(sessions: sessionmaker[Session]) -> None:
    with sessions() as db:
        for read in (get_timeline, get_history):
            with pytest.raises(ServiceError) as raised:
                read(db, "nope")
            assert raised.value.code == "NOT_FOUND"


# --- the render request ---------------------------------------------------------------------


def test_the_render_request_carries_the_current_timeline_and_the_rights(
    sessions: sessionmaker[Session], video_id: str
) -> None:
    session_id = new_session(sessions, video_id)
    run_instruction(sessions, session_id, "Cut the first 10 seconds", mock_deps())
    rights = RenderRights(source_licence="own work", source_consent="speaker agreed")

    with sessions() as db:
        request = render_request_for(db, session_id, "social", True, rights)
        timeline = get_timeline(db, session_id)

    assert request.video_id == video_id
    assert request.timeline == timeline
    assert (request.preset, request.preview_720p, request.rights) == ("social", True, rights)
    assert request.music_seeds == {}


def test_generated_music_seeds_come_from_the_history_by_music_id(
    sessions: sessionmaker[Session], video_id: str
) -> None:
    session_id = new_session(sessions, video_id)
    state = load_state(sessions, session_id)
    music = OpMusic(
        asset_sha256="ef" * 32,
        generated_seed=7,
        placement="whole_video",
        gain_db=-12.0,
        duck_db=-18.0,
        why=Provenance(instruction="add music"),
    )
    with sessions() as db:
        record = db.get(SessionRecord, session_id)
        assert record is not None
        record.state = state_to_json(
            SessionState(
                source=state.source,
                transcript_sha256=state.transcript_sha256,
                view=state.view,
                history=add_group(state.history, "add music", [music]),
                pending=None,
            )
        )
        db.commit()

    with sessions() as db:
        request = render_request_for(db, session_id, "podcast", False, RenderRights())

    assert [m.music_id for m in request.timeline.music] == list(request.music_seeds)
    assert list(request.music_seeds.values()) == [7]


# --- language-model tokens per session (I9) ----------------------------------------------


def test_a_new_session_has_used_no_language_model_tokens(
    sessions: sessionmaker[Session], video_id: str
) -> None:
    session_id = new_session(sessions, video_id)
    with sessions() as db:
        record = db.get(SessionRecord, session_id)
        assert record is not None and record.state["llm_usage"] == {}


def test_a_session_adds_up_the_tokens_its_instructions_used(
    sessions: sessionmaker[Session], video_id: str
) -> None:
    from app.engine.apply import Deps
    from app.parser.llm import GroqClient, GroqParser, UsageMeter
    from tests.fixtures.llm import FakePost, FakeSleep, chat_reply, intent_dict, time_target

    session_id = new_session(sessions, video_id)
    good = {"intents": [intent_dict("cut", target=time_target("0:01 to 0:03"))]}
    usage = {"prompt_tokens": 900, "completion_tokens": 40}
    base = mock_deps()
    # the first is answered by the rule router (no model call, no tokens); the others need the model
    for text in ["cut 0:01 to 0:03", "trim around 0:01 to 0:03", "trim that again please"]:
        meter = UsageMeter()
        client = GroqClient(
            "gsk-x", post=FakePost(chat_reply(good, usage=usage)), sleep=FakeSleep(), meter=meter
        )
        parser = GroqParser(
            client, model="openai/gpt-oss-120b", fallback_model="openai/gpt-oss-20b"
        )
        deps = Deps(
            route=base.route, parser=parser, decider=base.decider, parse_time=base.parse_time
        )
        run_instruction(sessions, session_id, text, deps, usage=meter)

    with sessions() as db:
        record = db.get(SessionRecord, session_id)
        assert record is not None
        assert record.state["llm_usage"] == {
            "openai/gpt-oss-120b": {"calls": 2, "prompt_tokens": 1800, "completion_tokens": 80}
        }
    assert load_state(sessions, session_id).history.groups  # the state itself still loads


def test_a_session_from_before_tokens_were_kept_stays_untracked(
    sessions: sessionmaker[Session], video_id: str
) -> None:
    """Its earlier calls were never counted, so a partial count would understate the cost."""
    from app.parser.llm import UsageMeter

    session_id = new_session(sessions, video_id)
    with sessions() as db:
        record = db.get(SessionRecord, session_id)
        assert record is not None
        record.state = {k: v for k, v in record.state.items() if k != "llm_usage"}
        db.commit()
    meter = UsageMeter()
    meter.by_model["m"] = {"calls": 1, "prompt_tokens": 5, "completion_tokens": 1}
    run_instruction(sessions, session_id, "undo", mock_deps(), usage=meter)

    with sessions() as db:
        record = db.get(SessionRecord, session_id)
        assert record is not None and "llm_usage" not in record.state
        assert (
            render_request_for(db, session_id, "podcast", False, RenderRights()).llm_usage is None
        )


def test_the_render_request_carries_the_session_s_tokens_and_the_speech_model(
    sessions: sessionmaker[Session], video_id: str
) -> None:
    session_id = new_session(sessions, video_id)
    with sessions() as db:
        request = render_request_for(db, session_id, "podcast", False, RenderRights())
    assert request.llm_usage == {}
    assert request.stt_used is None  # seed_ready_video stores no stt entry: an older intake


# ---------------- topic search wiring (A2c) ----------------
def _store_embeddings(sessions: sessionmaker[Session], video_id: str, model: str) -> None:
    from app.db import TranscriptRecord
    from app.media.embed import MockEmbedder, embed_sentences

    with sessions() as db:
        record = db.get(TranscriptRecord, video_id)
        assert record is not None
        state = load_state(sessions, new_session(sessions, video_id))
        document = embed_sentences(
            MockEmbedder(), [(s.sentence_id, s.text) for s in state.view.sentences]
        )
        record.json = {**record.json, "embeddings": {**document, "model": model}}
        db.commit()


def _deps_seen(
    sessions: sessionmaker[Session], video_id: str, monkeypatch: pytest.MonkeyPatch
) -> list[object]:
    import app.jobs.sessions as service
    from app.media.embed import MockEmbedder

    seen: list[object] = []
    real = service.apply_instruction

    def spy(state: SessionState, instruction: str, deps: object) -> object:
        seen.append(deps)
        return real(state, instruction, deps)  # type: ignore[arg-type]

    monkeypatch.setattr(service, "apply_instruction", spy)
    session_id = new_session(sessions, video_id)
    run_instruction(sessions, session_id, "undo", mock_deps(), embedder=MockEmbedder())
    return seen


def test_stored_embeddings_give_the_engine_topic_scores(
    sessions: sessionmaker[Session], video_id: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.media.embed import MockEmbedder

    _store_embeddings(sessions, video_id, MockEmbedder.model)
    (deps,) = _deps_seen(sessions, video_id, monkeypatch)
    scores = deps.topic_scores("hello")  # type: ignore[attr-defined]
    assert scores and all(sid.startswith("s_") for sid in scores)


def _stored_model(sessions: sessionmaker[Session], video_id: str) -> object:
    from app.db import TranscriptRecord

    with sessions() as db:
        record = db.get(TranscriptRecord, video_id)
        assert record is not None
        return (record.json.get("embeddings") or {}).get("model")


def test_embeddings_from_another_model_are_made_again(
    sessions: sessionmaker[Session], video_id: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Vectors from two models are never mixed: the stored ones are replaced, once."""
    from app.media.embed import MockEmbedder

    _store_embeddings(sessions, video_id, "some-other-model")
    (deps,) = _deps_seen(sessions, video_id, monkeypatch)
    assert deps.topic_scores is not None  # type: ignore[attr-defined]
    assert _stored_model(sessions, video_id) == MockEmbedder.model


def test_an_older_intake_without_embeddings_is_backfilled_without_speech_to_text(
    sessions: sessionmaker[Session], video_id: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A video ingested before ADR-0011 gets its vectors from the words it already has."""
    from app.media.embed import MockEmbedder

    assert _stored_model(sessions, video_id) is None
    (deps,) = _deps_seen(sessions, video_id, monkeypatch)
    assert deps.topic_scores is not None  # type: ignore[attr-defined]
    assert _stored_model(sessions, video_id) == MockEmbedder.model


def test_without_an_embedder_the_decider_still_scores(
    sessions: sessionmaker[Session], video_id: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    import app.jobs.sessions as service

    seen: list[object] = []
    real = service.apply_instruction

    def spy(state: SessionState, instruction: str, deps: object) -> object:
        seen.append(deps)
        return real(state, instruction, deps)  # type: ignore[arg-type]

    monkeypatch.setattr(service, "apply_instruction", spy)
    run_instruction(sessions, new_session(sessions, video_id), "undo", mock_deps())
    assert seen[0].topic_scores is None  # type: ignore[attr-defined]
    assert _stored_model(sessions, video_id) is None
