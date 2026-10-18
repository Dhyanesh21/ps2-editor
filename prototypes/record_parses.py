"""Record REAL Groq parses of the 15 instructions in examples.py (needs GROQ_API_KEY in .env).

    python prototypes/record_parses.py --only 1                 # one call, to see it work
    python prototypes/record_parses.py                          # all 15
    python prototypes/record_parses.py --out tests/fixtures/parses   # save as test fixtures

Each reply is checked against the Intents written by hand in examples.py and printed as
MATCH / DIFF. Recordings go to --out (default: a scratch folder), never over a fixture unless you
point --out at the fixtures folder. The key is read from .env into this process only; every line
printed is scrubbed of it, and it is never written to a file.
"""

import argparse
import contextlib
import importlib.util
import io
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def load_env(path: Path) -> None:
    """KEY=VALUE lines into os.environ (existing variables win). Values are never printed."""
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, _, value = line.partition("=")
            os.environ.setdefault(key.strip(), value.strip().strip("'\""))


load_env(ROOT / ".env")

from pydantic import ValidationError

from app.engine.models import (
    ContextCaption,
    ContextGroup,
    ParseContext,
    ParseResult,
)
from app.engine.validator import LanguageError
from app.parser.config import LlmSettings
from app.parser.llm import (
    SYSTEM_PROMPT,
    BadOutput,
    GroqClient,
    _transport,
    _user_message,
    strict_schema,
)


def examples() -> list[tuple[str, dict]]:  # type: ignore[type-arg]
    """(instruction, expected Intents) from examples.py, whose import prints a line: silence it."""
    spec = importlib.util.spec_from_file_location("examples", ROOT / "prototypes" / "examples.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(ROOT / "prototypes"))
    here = os.getcwd()
    with tempfile.TemporaryDirectory() as scratch, contextlib.redirect_stdout(io.StringIO()):
        os.chdir(scratch)  # examples.py writes parse_result.schema.json into the current folder
        try:
            spec.loader.exec_module(module)
        finally:
            os.chdir(here)
    # "Remove the part about pricing (answer: the second one)": the note is not part of the text
    return [(re.sub(r"\s*\(answer:.*\)$", "", text), intent) for text, intent, _ in module.EXAMPLES]


CONTEXT = ParseContext(
    duration_ms=300_000,
    captions=[ContextCaption(caption_id="cap_0001", text="Welcome!")],
    groups=[
        ContextGroup(group_id="g_0001", instruction="Add a caption 'Welcome!'", enabled=True),
        ContextGroup(group_id="g_0002", instruction="Cut the intro", enabled=True),
    ],
    speakers=["speaker_1"],
)


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", type=int, help="record just this example (1-based)")
    ap.add_argument("--out", type=Path, help="folder for the recordings")
    ap.add_argument(
        "--pause",
        type=float,
        default=20.0,
        help="seconds between calls (free tier: 8000 tokens/min, ~2000 per call)",
    )
    ap.add_argument("--force", action="store_true", help="record again even if a file exists")
    ap.add_argument("--debug", action="store_true", help="print the status of any non-200 answer")
    args = ap.parse_args()

    settings = LlmSettings()
    key = settings.groq_api_key.get_secret_value().strip()
    if not key:
        print("No GROQ_API_KEY in .env or the environment.")
        return 2

    def scrub(text: str) -> str:
        return text.replace(key, "***")

    out = args.out or Path(tempfile.gettempdir()) / "incubrix_recorded_parses"
    out.mkdir(parents=True, exist_ok=True)

    def spy(url: str, headers: dict[str, str], data: bytes, timeout_s: int) -> tuple[int, bytes]:
        status, payload = _transport(url, headers, data, timeout_s)
        if args.debug and status != 200:
            print(f"      HTTP {status}: {scrub(payload[:400].decode('utf-8', 'replace'))}")
        return status, payload

    client = GroqClient(
        key, post=spy, timeout_s=settings.llm_timeout_s, backoff_s=settings.llm_backoff_s
    )
    schema = strict_schema(ParseResult)
    models = (settings.llm_model, settings.llm_fallback_model)
    print(f"models: {models[0]} (retry: {models[1]}); saving to {out}\n")

    wanted = list(enumerate(examples(), start=1))
    if args.only:
        wanted = [w for w in wanted if w[0] == args.only]
    matches = failures = differ = 0
    called = False
    for number, (instruction, expected) in wanted:
        if (out / f"{slug(instruction)}.json").exists() and not args.force:
            print(f"{number:>2}. kept     {instruction} (already recorded)")
            continue
        if called:
            time.sleep(args.pause)  # stay under the free tier's rate limit
        called = True
        got = None
        for model in models:
            try:
                raw = client.chat_json(
                    model=model,
                    system=SYSTEM_PROMPT,
                    user=_user_message(instruction, CONTEXT),
                    name="parse_result",
                    schema=schema,
                )
                got = ParseResult.model_validate(raw)
                break
            except (BadOutput, ValidationError) as error:
                print(f"  [{number}] {model}: unusable ({scrub(type(error).__name__)}), retrying")
            except LanguageError as error:
                print(f"  [{number}] {error.code}: {scrub(error.message)}")
                break
        if got is None:
            failures += 1
            print(f"{number:>2}. FAILED   {instruction}")
            continue
        want = ParseResult.model_validate(expected)
        same = got.model_dump(exclude_none=True) == want.model_dump(exclude_none=True)
        matches += same
        differ += not same
        print(f"{number:>2}. {'MATCH ' if same else 'DIFF  '}  {instruction}")
        if not same:
            print("      expected:", json.dumps(want.model_dump(exclude_none=True)))
            print("      got:     ", json.dumps(got.model_dump(exclude_none=True)))
        doc = {"instruction": instruction, "result": got.model_dump(mode="json")}
        (out / f"{slug(instruction)}.json").write_text(json.dumps(doc, indent=2) + "\n")
    print(f"\n{matches} match, {differ} differ, {failures} failed")
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
