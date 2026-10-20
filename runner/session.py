"""Sessions: a video and a list of steps, run against the API; every result of a run in one folder.

A step is an instruction (with an optional `answer:` sent when it needs clarification) or a
render. Every POST goes through `submit_and_follow`, so a step reads the same whether the server
answered 200 or 202.
"""

import json
import mimetypes
import re
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from runner.follow import Outcome, Poll, submit_and_follow
from runner.http import Body, Transport, TransportError, json_body, multipart_body

V1 = "/api/v1"
BUSY = "PROVIDER_UNAVAILABLE"  # README: the language model is busy or down; nothing was changed
LENGTH = re.compile(r"^(?:(\d+):)?(\d+(?:\.\d+)?)$")  # "3:12.784", "0:50", "12.5"


class SessionFileError(Exception):
    """A session file that cannot be run; the message names the file and the field."""


def parse_length(text: str) -> Fraction:
    """'m:ss.fff' or seconds, read exactly (no float)."""
    found = LENGTH.match(text.strip())
    if found is None:
        raise ValueError(f"'{text}' is not a length like 3:12.784 or 12.5")
    minutes, seconds = found.groups()
    return Fraction(int(minutes or 0) * 60) + Fraction(seconds)


class Expect(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    status: Literal["applied", "needs_clarification", "rejected", "succeeded", "failed"] | None = (
        None
    )
    code: str | None = None  # the README error code of a rejection or a failed job
    length: str | None = None  # the timeline's length after the step, checked to 1 frame
    summary_contains: str | None = None
    sync: bool | None = None  # render: the manifest's sync check passed and matches the timeline
    options: int | None = None  # a question: how many options it lists
    options_contain: list[str] | None = None  # a question: each text is in some option's label
    warnings_contain: list[str] | None = None  # each warning code is on the step's answer

    @model_validator(mode="after")
    def _length_reads(self) -> "Expect":
        if self.length is not None:
            parse_length(self.length)
        return self


class Step(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    instruction: str | None = None
    answer: str | None = None
    render: dict[str, Any] | None = None  # the render body: preset, preview_720p, rights
    expect: Expect = Expect()

    @model_validator(mode="after")
    def _one_kind(self) -> "Step":
        if (self.instruction is None) == (self.render is None):
            raise ValueError("a step is either `instruction:` or `render:`, exactly one")
        if self.answer is not None and self.instruction is None:
            raise ValueError("`answer:` belongs to an instruction step")
        return self


class _File(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(pattern=r"^[A-Za-z0-9_-]+$")  # used in keys and as the result folder
    video: str  # relative to the session file's folder
    # each code is among the transcript findings POST /sessions returned (O1b, O1d)
    data_warnings_contain: list[str] | None = None
    steps: list[Step] = Field(min_length=1)


@dataclass(frozen=True)
class Session:
    name: str
    video: Path
    steps: tuple[Step, ...]
    file: Path
    data_warnings_contain: tuple[str, ...] = ()


def load_session(path: Path) -> Session:
    try:
        raw = yaml.safe_load(path.read_text())
    except (OSError, yaml.YAMLError) as error:
        raise SessionFileError(f"{path}: {error}") from None
    try:
        parsed = _File.model_validate(raw)
    except ValidationError as error:
        first = error.errors()[0]
        where = ".".join(str(part) for part in first["loc"]) or "(the file)"
        raise SessionFileError(f"{path}: {where}: {first['msg']}") from None
    wanted = tuple(parsed.data_warnings_contain or ())
    return Session(parsed.name, path.parent / parsed.video, tuple(parsed.steps), path, wanted)


def find_sessions(target: Path) -> list[Path]:
    """A session file, or every .yaml/.yml in a folder, in name order."""
    if target.is_dir():
        return sorted(p for p in target.iterdir() if p.suffix in (".yaml", ".yml"))
    return [target]


# --- running ---------------------------------------------------------------------------------


def _error(code: str, message: str) -> dict[str, Any]:
    return {"code": code, "message": message, "retryable": False, "details": {}}


def _check(name: str, passed: bool, detail: str = "") -> dict[str, Any]:
    return {"name": name, "passed": passed, "detail": detail}


def _reply(sent: str, outcome: Outcome) -> dict[str, Any]:
    status = outcome.body.get("status") if outcome.body else None
    return {
        "sent": sent,
        "http_status": outcome.http_status,
        "path": outcome.path,
        "polls": outcome.polls,
        "attempts": outcome.attempts,
        "status": status,
        "answer": outcome.body,
        "error": outcome.error,
    }


class _Run:
    def __init__(
        self,
        spec: Session,
        transport: Transport,
        run_id: str,
        poll: Poll,
        retries: int,
        busy: tuple[int, float] = (0, 0.0),
    ) -> None:
        self.spec = spec
        self.transport = transport
        self.run_id = run_id
        self.poll = poll
        self.retries = retries
        self.busy_retries, self.busy_wait_s = busy
        self.session_id = ""

    def submit(self, path: str, body: Body, n: int, kind: str) -> Outcome:
        """Keys are per run: a retry inside the run is safe, and a new run does the work again."""
        return submit_and_follow(
            self.transport,
            path,
            body,
            key=f"{self.run_id}:{self.spec.name}:{n}:{kind}",
            correlation_id=f"{self.run_id}:{self.spec.name}:{n}",
            poll=self.poll,
            retries=self.retries,
        )

    def say(self, record: dict[str, Any], text: str, n: int, kind: str) -> Outcome:
        """Send one instruction (or answer) and record each reply. A busy language model comes
        back as a rejected PROVIDER_UNAVAILABLE answer to a request that did finish, so it is
        waited out and sent again under a new key (the old key would replay the rejection)."""
        path = f"{V1}/sessions/{self.session_id}/instructions"
        outcome = self.submit(path, json_body({"instruction": text}), n, kind)
        record["replies"].append(_reply(text, outcome))
        for attempt in range(1, self.busy_retries + 1):
            body = outcome.body or {}
            if body.get("status") != "rejected" or body.get("code") != BUSY:
                break
            self.poll.sleep(self.busy_wait_s)
            outcome = self.submit(
                path, json_body({"instruction": text}), n, f"{kind}-busy{attempt}"
            )
            record["replies"].append(_reply(text, outcome))
        return outcome

    def get(self, path: str) -> tuple[dict[str, Any] | None, str]:
        try:
            reply = self.transport.request("GET", path, {})
        except TransportError as error:
            return None, str(error)
        if reply.status != 200 or not isinstance(reply.body, dict):
            return None, f"GET {path} answered {reply.status}"
        return reply.body, ""

    def timeline(self) -> tuple[dict[str, Any] | None, str]:
        return self.get(f"{V1}/sessions/{self.session_id}/timeline")

    def length_check(self, expected: str) -> tuple[dict[str, Any], dict[str, Any]]:
        timeline, problem = self.timeline()
        if timeline is None:
            return {"expected": expected}, _check("length", False, problem)
        frames = int(timeline["duration"]["out_frames"])
        fps = Fraction(timeline["source"]["fps"]["num"], timeline["source"]["fps"]["den"])
        actual, want, frame = frames / fps, parse_length(expected), 1 / fps
        record = {
            "expected": expected,
            "actual_frames": frames,
            "actual_s": round(float(actual), 3),
            "fps": f"{fps.numerator}/{fps.denominator}",
        }
        off = abs(actual - want)
        detail = f"{float(actual):.3f} s, expected {expected} ({float(off / frame):.2f} frames off)"
        return record, _check("length", off <= frame, detail)

    def instruction(self, n: int, step: Step) -> dict[str, Any]:
        assert step.instruction is not None
        expect = step.expect
        record: dict[str, Any] = {
            "n": n,
            "kind": "instruction",
            "instruction": step.instruction,
            "answer": step.answer,
            "expect": expect.model_dump(exclude_none=True),
            "replies": [],
            "answer_sent": False,
        }
        outcome = self.say(record, step.instruction, n, "edit")
        asked = outcome.body is not None and outcome.body.get("status") == "needs_clarification"
        if asked and step.answer is not None:
            outcome = self.say(record, step.answer, n, "answer")
            record["answer_sent"] = True
        last = record["replies"][-1]
        record["status"], record["timeline_hash"] = last["status"], None
        if outcome.body is not None:
            record["timeline_hash"] = outcome.body.get("timeline_hash")

        want = expect.status or "applied"
        checks: list[dict[str, Any]] = []
        if outcome.error is not None:
            checks.append(_check("status", False, f"error {outcome.error.get('code')}"))
        elif last["status"] == "needs_clarification" and want != "needs_clarification":
            checks.append(_check("status", False, "the step asked a question and has no answer:"))
        else:
            got = last["status"]
            checks.append(_check("status", got == want, f"expected {want}, got {got}"))
        if expect.code is not None:
            got_code = (outcome.body or {}).get("code") or (outcome.error or {}).get("code")
            checks.append(_check("code", got_code == expect.code, f"got {got_code}"))
        if expect.summary_contains is not None:
            summary = (outcome.body or {}).get("summary") or ""
            checks.append(_check("summary", expect.summary_contains in summary, summary))
        if expect.options is not None or expect.options_contain is not None:
            question = (outcome.body or {}).get("question") or {}
            labels = [o.get("label", "") for o in question.get("options") or []]
            record["options"] = labels
            if expect.options is not None:
                checks.append(_check("options", len(labels) == expect.options, f"{len(labels)}"))
            for text in expect.options_contain or []:
                checks.append(
                    _check("options_contain", any(text in label for label in labels), text)
                )
        record["warnings"] = [w.get("code") for w in (outcome.body or {}).get("warnings") or []]
        for code in expect.warnings_contain or []:
            checks.append(_check("warnings_contain", code in record["warnings"], code))
        if expect.length is not None:
            record["length"], check = self.length_check(expect.length)
            checks.append(check)
        record["checks"] = checks
        record["passed"] = all(c["passed"] for c in checks)
        return record

    def render(self, n: int, step: Step) -> dict[str, Any]:
        expect = step.expect
        path = f"{V1}/sessions/{self.session_id}/render"
        outcome = self.submit(path, json_body(step.render or {}), n, "render")
        job = outcome.body or outcome.job or {}
        links: dict[str, str] = job.get("links") or {}
        record: dict[str, Any] = {
            "n": n,
            "kind": "render",
            "render": step.render,
            "expect": expect.model_dump(exclude_none=True),
            "http_status": outcome.http_status,
            "path": outcome.path,
            "polls": outcome.polls,
            "attempts": outcome.attempts,
            "job_id": job.get("job_id"),
            "status": job.get("status"),
            "error": outcome.error,
            "links": links,
            "manifest": None,
            "sync": None,
        }
        if "manifest" in links:
            try:
                record["manifest"] = json.loads(self.transport.fetch(links["manifest"]))
                record["sync"] = record["manifest"].get("sync")
            except (TransportError, json.JSONDecodeError) as error:
                record["error"] = record["error"] or _error(
                    "RUNNER_MANIFEST_UNREADABLE", str(error)
                )

        want = expect.status or "succeeded"
        got = record["status"]
        checks = [_check("status", got == want and outcome.error is None, f"got {got}")]
        if expect.code is not None:
            got_code = (outcome.error or {}).get("code")
            checks.append(_check("code", got_code == expect.code, f"got {got_code}"))
        if expect.sync:
            checks.append(self.sync_check(record["sync"]))
        record["checks"] = checks
        record["passed"] = all(c["passed"] for c in checks)
        return record

    def sync_check(self, sync: dict[str, Any] | None) -> dict[str, Any]:
        """The render's own check passed, and it was measured against this session's timeline."""
        if not sync:
            return _check("sync", False, "no manifest with a sync section")
        timeline, problem = self.timeline()
        if timeline is None:
            return _check("sync", False, problem)
        frames = timeline["duration"]["out_frames"]
        ok = sync.get("ok") is True and sync.get("expected_frames") == frames
        detail = (
            f"sync.ok={sync.get('ok')}, expected_frames={sync.get('expected_frames')}, "
            f"video_frames={sync.get('video_frames')}, timeline out_frames={frames}"
        )
        return _check("sync", ok, detail)


def run_session(
    spec: Session,
    transport: Transport,
    *,
    run_id: str,
    poll: Poll,
    retries: int = 2,
    busy_retries: int = 3,
    busy_wait_s: float = 30.0,  # Groq's free tier allows 8000 tokens a minute
) -> dict[str, Any]:
    """Upload the video, make a session, run every step (a failed step does not stop the rest)."""
    started = poll.clock()
    result: dict[str, Any] = {
        "session": spec.name,
        "file": str(spec.file),
        "run_id": run_id,
        "video": str(spec.video),
        "video_id": None,
        "session_id": None,
        "steps": [],
        "final_timeline_hash": None,
        "timeline": None,
        "data_warnings": [],
        "data_warnings_missing": [],
        "error": None,
        "passed": False,
    }
    run = _Run(spec, transport, run_id, poll, retries, (busy_retries, busy_wait_s))
    try:
        data = spec.video.read_bytes()
    except OSError as error:
        result["error"] = _error("RUNNER_VIDEO_UNREADABLE", f"{spec.video}: {error.strerror}")
        return result
    kind = mimetypes.guess_type(spec.video.name)[0] or "video/mp4"
    upload = run.submit(
        f"{V1}/videos", multipart_body("file", spec.video.name, data, kind), 0, "upload"
    )
    del data
    if upload.error is not None or upload.body is None:
        result["error"] = upload.error
        return result
    result["video_id"] = upload.body.get("video_id")
    created = run.submit(
        f"{V1}/sessions", json_body({"video_id": result["video_id"]}), 0, "session"
    )
    if created.error is not None or created.body is None:
        result["error"] = created.error
        return result
    run.session_id = result["session_id"] = created.body["session_id"]
    result["data_warnings"] = created.body.get("data_warnings") or []
    codes = {w.get("code") for w in result["data_warnings"]}
    result["data_warnings_missing"] = [c for c in spec.data_warnings_contain if c not in codes]

    for n, step in enumerate(spec.steps, start=1):
        record = run.instruction(n, step) if step.instruction is not None else run.render(n, step)
        result["steps"].append(record)
        if record["kind"] == "instruction" and record["timeline_hash"]:
            result["final_timeline_hash"] = record["timeline_hash"]
    result["timeline"], _ = run.timeline()
    result["seconds"] = round(poll.clock() - started, 3)
    result["passed"] = (
        all(s["passed"] for s in result["steps"]) and not result["data_warnings_missing"]
    )
    return result


def run(
    paths: list[Path],
    transport: Transport,
    out_dir: Path,
    *,
    run_id: str,
    poll: Poll,
    retries: int = 2,
    busy_retries: int = 3,
    busy_wait_s: float = 30.0,
) -> dict[str, Any]:
    """Run every session and write it all to `out_dir`: <session>/results.json (+ timeline.json)
    and one summary.json."""
    out_dir.mkdir(parents=True, exist_ok=True)
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for path in paths:
        try:
            spec = load_session(path)
            if spec.name in seen:
                raise SessionFileError(f"{path}: name: '{spec.name}' is used by another session")
            seen.add(spec.name)
            result = run_session(
                spec,
                transport,
                run_id=run_id,
                poll=poll,
                retries=retries,
                busy_retries=busy_retries,
                busy_wait_s=busy_wait_s,
            )
        except SessionFileError as error:
            result = {"session": path.stem, "file": str(path), "run_id": run_id, "steps": []}
            result.update(error=_error("RUNNER_BAD_SESSION_FILE", str(error)), passed=False)
            result["final_timeline_hash"] = None
        folder = out_dir / result["session"]
        folder.mkdir(parents=True, exist_ok=True)
        timeline = result.pop("timeline", None)
        if timeline is not None:
            _write(folder / "timeline.json", timeline)
        _write(folder / "results.json", result)
        rows.append(
            {
                "session": result["session"],
                "file": result["file"],
                "passed": result["passed"],
                "final_timeline_hash": result["final_timeline_hash"],
                "failed_steps": [s["n"] for s in result["steps"] if not s["passed"]],
                "error": result["error"],
                "seconds": result.get("seconds"),
            }
        )
    summary = {"run_id": run_id, "passed": all(r["passed"] for r in rows), "sessions": rows}
    _write(out_dir / "summary.json", summary)
    return summary


def _write(path: Path, data: Any) -> None:
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")
