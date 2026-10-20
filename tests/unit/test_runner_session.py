"""Sessions: a YAML file of steps run against the API, every result of a run in one folder (I10).

The API is a script of replies here, so each case controls exactly what the server says.
`test_runner_against_api.py` runs the same code against the real app.
"""

import json
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from runner.follow import Poll
from runner.http import Reply
from runner.session import (
    SessionFileError,
    find_sessions,
    load_session,
    parse_length,
    run,
    run_session,
)
from tests.fixtures.runner import ScriptedTransport, answer, job, reply

FAST = Poll(interval_s=0.0, timeout_s=60.0, sleep=lambda _: None)
FPS = (30000, 1001)


def timeline(out_frames: int, timeline_hash: str = "t" * 64) -> dict[str, Any]:
    return {
        "source": {"fps": {"num": FPS[0], "den": FPS[1]}},
        "duration": {"out_frames": out_frames, "ms": out_frames * 1001 // 30},
        "segments": [],
    }


def opening() -> list[Reply]:
    """Upload (202, then the intake job succeeds) and the session (201)."""
    return [
        reply(202, job("job_up", "queued", kind="intake"), location="/api/v1/jobs/job_up"),
        reply(200, job("job_up", "succeeded", kind="intake", video_id="vid_1")),
        reply(201, {"session_id": "ses_1", "video_id": "vid_1"}),
    ]


def write_session(folder: Path, name: str, steps: list[dict[str, Any]]) -> Path:
    (folder / "clip.mp4").write_bytes(b"not really a video")
    path = folder / f"{name}.yaml"
    import yaml

    path.write_text(yaml.safe_dump({"name": name, "video": "clip.mp4", "steps": steps}))
    return path


def go(path: Path, replies: list[Reply], run_id: str = "run1") -> tuple[dict[str, Any], Any]:
    transport = ScriptedTransport(replies)
    result = run_session(load_session(path), transport, run_id=run_id, poll=FAST)
    return result, transport


# --- the file --------------------------------------------------------------------------------


def test_a_session_file_loads_with_its_steps(tmp_path: Path) -> None:
    path = write_session(
        tmp_path,
        "s",
        [
            {"instruction": "Cut the part about pricing", "answer": "the second one"},
            {"instruction": "undo", "expect": {"status": "applied", "length": "0:20.5"}},
            {"render": {"preset": "podcast"}, "expect": {"sync": True}},
        ],
    )
    spec = load_session(path)
    assert spec.name == "s" and spec.video == tmp_path / "clip.mp4"
    assert [s.instruction for s in spec.steps] == ["Cut the part about pricing", "undo", None]
    assert spec.steps[0].answer == "the second one"
    assert spec.steps[1].expect.length == "0:20.5"
    assert spec.steps[2].render == {"preset": "podcast"} and spec.steps[2].expect.sync is True


@pytest.mark.parametrize(
    ("steps", "named"),
    [
        ([{"instruction": "undo", "expect": {"lenght": "0:10"}}], "steps.0.expect.lenght"),
        ([{"instruction": "undo"}, {"render": {}, "answer": "yes"}], "steps.1"),
        ([{"answer": "the first one"}], "steps.0"),
        ([], "steps"),
    ],
)
def test_a_bad_session_file_names_the_field_that_is_wrong(
    tmp_path: Path, steps: list[dict[str, Any]], named: str
) -> None:
    path = write_session(tmp_path, "bad", steps)
    with pytest.raises(SessionFileError) as error:
        load_session(path)
    assert named in str(error.value) and "bad.yaml" in str(error.value)


def test_a_folder_runs_every_yaml_in_name_order(tmp_path: Path) -> None:
    for name in ["b_second", "a_first", "c_third"]:
        write_session(tmp_path, name, [{"instruction": "undo"}])
    (tmp_path / "notes.txt").write_text("not a session")
    assert [p.name for p in find_sessions(tmp_path)] == [
        "a_first.yaml",
        "b_second.yaml",
        "c_third.yaml",
    ]
    assert find_sessions(tmp_path / "a_first.yaml") == [tmp_path / "a_first.yaml"]


@pytest.mark.parametrize(
    ("text", "seconds"),
    [("0:50", Fraction(50)), ("3:12.784", Fraction(192784, 1000)), ("12.5", Fraction(25, 2))],
)
def test_lengths_are_read_exactly(text: str, seconds: Fraction) -> None:
    assert parse_length(text) == seconds


# --- running ---------------------------------------------------------------------------------


def test_the_video_is_uploaded_and_a_session_made_before_the_steps(tmp_path: Path) -> None:
    path = write_session(tmp_path, "s", [{"instruction": "undo"}])
    result, transport = go(path, opening() + [reply(200, answer()), reply(200, timeline(600))])
    upload, _poll, session, edit, final = transport.sent
    assert (upload.method, upload.path) == ("POST", "/api/v1/videos")
    assert upload.headers["Content-Type"].startswith("multipart/form-data; boundary=")
    assert b"not really a video" in (upload.body or b"")
    assert (session.path, json.loads(session.body or b"")) == (
        "/api/v1/sessions",
        {"video_id": "vid_1"},
    )
    assert edit.path == "/api/v1/sessions/ses_1/instructions"
    assert (final.method, final.path) == ("GET", "/api/v1/sessions/ses_1/timeline")
    assert result["passed"] is True and result["session_id"] == "ses_1"


def test_an_answer_is_sent_only_when_the_step_needs_clarification(tmp_path: Path) -> None:
    path = write_session(
        tmp_path,
        "s",
        [
            {"instruction": "Cut the part about pricing", "answer": "the second one"},
            {"instruction": "undo", "answer": "never sent"},
        ],
    )
    question = answer("needs_clarification", question={"question": "Which?", "options": []})
    result, transport = go(
        path,
        opening()
        + [reply(200, question), reply(200, answer(timeline_hash="a" * 64))]
        + [reply(200, answer(timeline_hash="b" * 64)), reply(200, timeline(600))],
    )
    sent = [
        json.loads(s.body or b"")["instruction"]
        for s in transport.sent
        if s.path.endswith("/instructions")
    ]
    assert sent == ["Cut the part about pricing", "the second one", "undo"]
    first, second = result["steps"]
    assert first["answer_sent"] is True and first["status"] == "applied"
    assert [r["status"] for r in first["replies"]] == ["needs_clarification", "applied"]
    assert second["answer_sent"] is False and len(second["replies"]) == 1
    assert result["final_timeline_hash"] == "b" * 64


def test_needs_clarification_without_an_answer_fails_the_step(tmp_path: Path) -> None:
    path = write_session(tmp_path, "s", [{"instruction": "Cut the part about pricing"}])
    question = answer("needs_clarification", question={"question": "Which?", "options": []})
    result, _ = go(path, opening() + [reply(200, question), reply(200, timeline(600))])
    assert result["passed"] is False
    assert any("no answer" in c["detail"] for c in result["steps"][0]["checks"] if not c["passed"])


def test_a_question_that_was_expected_passes(tmp_path: Path) -> None:
    path = write_session(
        tmp_path,
        "s",
        [
            {
                "instruction": "Cut the part about pricing",
                "expect": {"status": "needs_clarification"},
            }
        ],
    )
    question = answer("needs_clarification", question={"question": "Which?", "options": []})
    result, _ = go(path, opening() + [reply(200, question), reply(200, timeline(600))])
    assert result["passed"] is True


def _pricing_question() -> dict[str, Any]:
    options = [
        {"option_id": "o_1", "label": "1:53 'People always ask me about pricing.'"},
        {"option_id": "o_2", "label": "2:04 'So the cost model changed last year.'"},
    ]
    return answer("needs_clarification", question={"question": "Which?", "options": options})


@pytest.mark.parametrize(
    ("expect", "passed"),
    [
        ({"options": 2, "options_contain": ["cost model", "pricing"]}, True),
        ({"options": 3}, False),
        ({"options_contain": ["costs you per month"]}, False),
    ],
)
def test_the_options_of_a_question_are_checked(
    tmp_path: Path, expect: dict[str, Any], passed: bool
) -> None:
    """A2c: a topic question is checked for what it shows before anything is cut."""
    step = {
        "instruction": "Remove the part about pricing",
        "expect": {"status": "needs_clarification", **expect},
    }
    path = write_session(tmp_path, "s", [step])
    result, _ = go(path, opening() + [reply(200, _pricing_question()), reply(200, timeline(600))])
    assert result["passed"] is passed


def test_a_rejection_is_checked_by_status_and_code(tmp_path: Path) -> None:
    path = write_session(
        tmp_path,
        "s",
        [{"instruction": "Speed up 10x", "expect": {"status": "rejected", "code": "SPEED_LIMIT"}}],
    )
    no = answer("rejected", code="SPEED_LIMIT")
    result, _ = go(path, opening() + [reply(200, no), reply(200, timeline(600))])
    assert result["passed"] is True
    wrong = answer("rejected", code="OUT_OF_RANGE")
    result, _ = go(path, opening() + [reply(200, wrong), reply(200, timeline(600))])
    assert result["passed"] is False


@pytest.mark.parametrize(
    ("codes", "passed"),
    [(["LOW_CONFIDENCE_WORD"], True), (["LOW_CONFIDENCE_WORD", "OVERLAPPING_SPEECH"], False)],
)
def test_the_warning_codes_of_an_answer_are_checked(
    tmp_path: Path, codes: list[str], passed: bool
) -> None:
    """O1b/O1d: a step can require warning codes on its answer."""
    step = {"instruction": "Bleep the word thank", "expect": {"warnings_contain": codes}}
    path = write_session(tmp_path, "s", [step])
    low = {"code": "LOW_CONFIDENCE_WORD", "message": "unsure", "word_ids": ["w_0001"]}
    result, _ = go(
        path, opening() + [reply(200, answer(warnings=[low])), reply(200, timeline(600))]
    )
    assert result["passed"] is passed
    assert result["steps"][0]["warnings"] == ["LOW_CONFIDENCE_WORD"]


@pytest.mark.parametrize(
    ("wanted", "passed"), [(["POSSIBLE_LABEL_SWAP"], True), (["OVERLAPPING_SPEECH"], False)]
)
def test_the_sessions_data_warnings_are_recorded_and_checked(
    tmp_path: Path, wanted: list[str], passed: bool
) -> None:
    (tmp_path / "clip.mp4").write_bytes(b"not really a video")
    path = tmp_path / "s.yaml"
    import yaml

    path.write_text(
        yaml.safe_dump(
            {
                "name": "s",
                "video": "clip.mp4",
                "data_warnings_contain": wanted,
                "steps": [{"instruction": "undo"}],
            }
        )
    )
    swap = {"code": "POSSIBLE_LABEL_SWAP", "message": "swap?", "word_ids": ["w_0002"]}
    created = reply(201, {"session_id": "ses_1", "video_id": "vid_1", "data_warnings": [swap]})
    replies = [*opening()[:2], created, reply(200, answer()), reply(200, timeline(600))]
    result, _ = go(path, replies)
    assert result["data_warnings"] == [swap]
    assert result["passed"] is passed


@pytest.mark.parametrize(("frames", "passes"), [(1500, True), (1501, True), (1502, False)])
def test_length_within_one_frame_passes_and_two_frames_fails(
    tmp_path: Path, frames: int, passes: bool
) -> None:
    # 1500 frames at 30000/1001 fps is exactly 50.05 s
    path = write_session(tmp_path, "s", [{"instruction": "undo", "expect": {"length": "0:50.05"}}])
    result, _ = go(
        path,
        opening()
        + [reply(200, answer()), reply(200, timeline(frames))]
        + [reply(200, timeline(frames))],
    )
    assert result["passed"] is passes
    check = result["steps"][0]["length"]
    assert check["actual_frames"] == frames and check["expected"] == "0:50.05"


def test_the_render_step_follows_the_job_and_checks_the_manifest(tmp_path: Path) -> None:
    path = write_session(
        tmp_path, "s", [{"render": {"preset": "podcast"}, "expect": {"sync": True}}]
    )
    links = {"output": "https://s3/o.mp4", "manifest": "https://s3/manifest.json"}
    manifest = {
        "sync": {"ok": True, "limit_frames": 1, "expected_frames": 600, "video_frames": 600}
    }
    transport = ScriptedTransport(
        opening()
        + [
            reply(202, job("job_r", "queued", kind="render"), location="/api/v1/jobs/job_r"),
            reply(200, job("job_r", "running", kind="render")),
            reply(200, job("job_r", "succeeded", kind="render", links=links)),
            reply(200, timeline(600)),
            reply(200, timeline(600)),
        ],
        files={"https://s3/manifest.json": json.dumps(manifest).encode()},
    )
    result = run_session(load_session(path), transport, run_id="run1", poll=FAST)
    step = result["steps"][0]
    assert result["passed"] is True, step["checks"]
    assert step["kind"] == "render" and step["links"] == links and step["sync"] == manifest["sync"]
    render = transport.sent[3]
    assert render.path == "/api/v1/sessions/ses_1/render"
    assert json.loads(render.body or b"") == {"preset": "podcast"}


def test_a_render_whose_manifest_disagrees_with_the_timeline_fails(tmp_path: Path) -> None:
    path = write_session(tmp_path, "s", [{"render": {}, "expect": {"sync": True}}])
    links = {"manifest": "https://s3/manifest.json"}
    manifest = {
        "sync": {"ok": True, "limit_frames": 1, "expected_frames": 590, "video_frames": 590}
    }
    transport = ScriptedTransport(
        opening()
        + [
            reply(202, job("job_r", "succeeded", kind="render", links=links)),
            reply(200, job("job_r", "succeeded", kind="render", links=links)),
            reply(200, timeline(600)),
            reply(200, timeline(600)),
        ],
        files={"https://s3/manifest.json": json.dumps(manifest).encode()},
    )
    result = run_session(load_session(path), transport, run_id="run1", poll=FAST)
    assert result["passed"] is False


def test_a_failed_upload_ends_the_session_with_the_error(tmp_path: Path) -> None:
    path = write_session(tmp_path, "s", [{"instruction": "undo"}])
    error = {"code": "NO_AUDIO_TRACK", "message": "no audio", "retryable": False, "details": {}}
    result, transport = go(
        path,
        [
            reply(202, job("job_up", "queued", kind="intake"), location="/api/v1/jobs/job_up"),
            reply(200, job("job_up", "failed", kind="intake", error=error)),
        ],
    )
    assert result["passed"] is False and result["error"] == error and result["steps"] == []
    assert len(transport.sent) == 2


def test_every_result_of_a_run_lands_in_one_folder(tmp_path: Path) -> None:
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    for name in ["one", "two"]:
        write_session(sessions, name, [{"instruction": "undo"}])
    replies = (opening() + [reply(200, answer()), reply(200, timeline(600))]) * 2
    out = tmp_path / "results" / "run1"
    summary = run(
        find_sessions(sessions), ScriptedTransport(replies), out, run_id="run1", poll=FAST
    )
    assert sorted(p.relative_to(out).as_posix() for p in out.rglob("*.json")) == [
        "one/results.json",
        "one/timeline.json",
        "summary.json",
        "two/results.json",
        "two/timeline.json",
    ]
    on_disk = json.loads((out / "summary.json").read_text())
    assert on_disk == summary and on_disk["run_id"] == "run1" and on_disk["passed"] is True
    assert [s["session"] for s in on_disk["sessions"]] == ["one", "two"]
    assert json.loads((out / "one" / "results.json").read_text())["final_timeline_hash"]


def test_a_retried_step_reuses_its_key_and_a_new_run_uses_new_keys(tmp_path: Path) -> None:
    path = write_session(tmp_path, "s", [{"instruction": "undo"}])
    busy = {"code": "RATE_LIMITED", "message": "slow down", "retryable": True, "details": {}}
    replies = opening() + [
        reply(429, {"error": busy}),
        reply(200, answer()),
        reply(200, timeline(1)),
    ]
    _, first = go(path, replies, run_id="run1")
    keys = [s.headers.get("Idempotency-Key") for s in first.sent if s.method == "POST"]
    assert keys == ["run1:s:0:upload", "run1:s:0:session", "run1:s:1:edit", "run1:s:1:edit"]
    _, second = go(path, opening() + [reply(200, answer()), reply(200, timeline(1))], run_id="run2")
    again = [s.headers.get("Idempotency-Key") for s in second.sent if s.method == "POST"]
    assert again == ["run2:s:0:upload", "run2:s:0:session", "run2:s:1:edit"]
    assert all(
        s.headers.get("X-Correlation-Id", "").startswith("run2:s:")
        for s in second.sent
        if s.method == "POST"
    )


def test_a_busy_language_model_is_waited_out_and_sent_again_with_a_new_key(tmp_path: Path) -> None:
    """README: PROVIDER_UNAVAILABLE is 'retryable later; nothing was changed'. It arrives as a
    rejected answer, and the request did finish, so the same key would replay the rejection."""
    path = write_session(tmp_path, "s", [{"instruction": "Make it 3x faster"}])
    busy = answer("rejected", code="PROVIDER_UNAVAILABLE")
    waits: list[float] = []
    poll = Poll(interval_s=0.0, timeout_s=60.0, sleep=waits.append)
    transport = ScriptedTransport(
        opening()
        + [reply(200, busy), reply(200, busy), reply(200, answer()), reply(200, timeline(1))]
    )
    result = run_session(load_session(path), transport, run_id="run1", poll=poll, busy_wait_s=20)
    step = result["steps"][0]
    assert result["passed"] is True and step["status"] == "applied"
    assert [r["status"] for r in step["replies"]] == ["rejected", "rejected", "applied"]
    keys = [
        s.headers["Idempotency-Key"] for s in transport.sent if s.path.endswith("/instructions")
    ]
    assert keys == ["run1:s:1:edit", "run1:s:1:edit-busy1", "run1:s:1:edit-busy2"]
    assert waits.count(20) == 2


def test_a_language_model_that_stays_busy_fails_the_step(tmp_path: Path) -> None:
    path = write_session(tmp_path, "s", [{"instruction": "Make it 3x faster"}])
    busy = answer("rejected", code="PROVIDER_UNAVAILABLE")
    replies = opening() + [reply(200, busy)] * 3 + [reply(200, timeline(1))]
    transport = ScriptedTransport(replies)
    result = run_session(
        load_session(path), transport, run_id="run1", poll=FAST, busy_retries=2, busy_wait_s=0
    )
    assert result["passed"] is False and len(result["steps"][0]["replies"]) == 3
