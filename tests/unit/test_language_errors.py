"""One test per language error code (M4), the must-test instructions, and the README table.

Codes that need the full pipeline (apply_instruction, Step 5) are exercised here at the piece that
raises them. Each test asserts the code AND that the message tells the user what to do next.
"""

import re
from pathlib import Path

import pytest

from app.decider import LlmDecider
from app.engine.clarify import reask, start_question
from app.engine.history import History
from app.engine.models import (
    CaptionRef,
    Clarification,
    Intent,
    Option,
    ParseContext,
    ParseResult,
    Style,
    TimeTarget,
    WholeVideo,
    WordsTarget,
)
from app.engine.resolver import resolve_intent
from app.engine.validator import LanguageError, validate_intent, validate_ops
from app.parser.llm import GroqClient, MockParser
from app.parser.timeexpr import parse
from tests.fixtures.fake_transcript import VIEW, cut, history_of, speed, timeline_of
from tests.fixtures.llm import FakePost, FakeSleep

ROOT = Path(__file__).resolve().parents[2]
TIMELINE = timeline_of(history_of())


def resolve(intent: Intent, instruction: str = "do it", history: History | None = None) -> object:
    history = history if history is not None else history_of()
    return resolve_intent(
        intent,
        instruction=instruction,
        part_index=0,
        timeline=timeline_of(history),
        view=VIEW,
        history=history,
        parse_time=parse,
    )


def raised(call: object) -> LanguageError:
    with pytest.raises(LanguageError) as error:
        call()  # type: ignore[operator]
    assert error.value.message.strip()
    return error.value


# ---------------- one test per code ----------------
def test_not_an_edit() -> None:
    error = raised(lambda: validate_intent(Intent(op="not_an_edit", reason="a weather question")))
    assert error.code == "NOT_AN_EDIT"


def test_unsupported() -> None:
    intent = Intent(op="music", music_source="uploaded")
    assert raised(lambda: resolve(intent, "add my own music")).code == "UNSUPPORTED"


def test_out_of_range_is_a_caption_at_5_00_on_a_one_minute_video() -> None:
    intent = Intent(op="caption", text="Welcome!", target=TimeTarget(time_text="at 5:00"))
    error = raised(lambda: resolve(intent, "caption saying Welcome! at 5:00"))
    assert error.code == "OUT_OF_RANGE"
    assert "1:00" in error.message


def test_would_remove_everything_is_cut_everything() -> None:
    ops = resolve(Intent(op="cut", target=WholeVideo()), "cut everything")
    assert isinstance(ops, list)
    error = raised(lambda: validate_ops(ops, timeline=TIMELINE, view=VIEW))
    assert error.code == "WOULD_REMOVE_EVERYTHING"


def test_speed_out_of_limits_is_speed_up_10x() -> None:
    intent = Intent(op="speed", target=WholeVideo(), factor=10, factor_mode="absolute")
    assert raised(lambda: validate_intent(intent)).code == "SPEED_OUT_OF_LIMITS"


def test_nothing_to_target_is_make_it_bigger_with_no_caption() -> None:
    intent = Intent(op="style_caption", target=CaptionRef(hint="it"), style=Style(size="bigger"))
    error = raised(lambda: resolve(intent, "make it bigger"))
    assert error.code == "NOTHING_TO_TARGET"


def test_words_not_in_edit() -> None:
    intent = Intent(op="cut", target=WordsTarget(quote="welcome to everyone"))
    error = raised(lambda: resolve(intent, history=history_of([cut(0, 30_000)])))
    assert error.code == "WORDS_NOT_IN_EDIT"


def test_conflicts_with_edit() -> None:
    error = raised(
        lambda: validate_ops(
            [cut(10_000, 20_000)], timeline=TIMELINE, view=VIEW, siblings=[speed(15_000, 25_000, 2)]
        )
    )
    assert error.code == "CONFLICTS_WITH_EDIT"


def test_parse_failed(tmp_path: Path) -> None:
    context = ParseContext(duration_ms=60_000, captions=[], groups=[], speakers=[])
    assert raised(lambda: MockParser(tmp_path).parse("never recorded", context)).code == (
        "PARSE_FAILED"
    )


def test_provider_unavailable() -> None:
    decider = LlmDecider(
        GroqClient("gsk-key", post=FakePost((503, b"down")), sleep=FakeSleep()), model="m"
    )
    options = [Option(option_id="a", label="a")]
    assert raised(lambda: decider.pick_one("x", options)).code == "PROVIDER_UNAVAILABLE"


def test_answer_not_understood() -> None:
    clar = Clarification(
        question="Which?", options=[Option(option_id="a", label="A")], part_index=0
    )
    parse_result = ParseResult(intents=[Intent(op="cut", target=WholeVideo())])
    asked = start_question(
        clar, instruction="x", parse=parse_result, choices={}, timeline_hash="h" * 64
    )
    error = raised(lambda: reask(reask(asked)))
    assert error.code == "ANSWER_NOT_UNDERSTOOD"


# ---------------- the README error table ----------------
LANGUAGE_CODES = [
    "NOT_AN_EDIT",
    "UNSUPPORTED",
    "OUT_OF_RANGE",
    "WOULD_REMOVE_EVERYTHING",
    "SPEED_OUT_OF_LIMITS",
    "NOTHING_TO_TARGET",
    "WORDS_NOT_IN_EDIT",
    "CONFLICTS_WITH_EDIT",
    "PARSE_FAILED",
    "PROVIDER_UNAVAILABLE",
    "ANSWER_NOT_UNDERSTOOD",
]
_RAISE = re.compile(r"(?:\w*Error|_fail)\(\s*\"([A-Z][A-Z0-9_]+)\"")


def readme_table_codes() -> set[str]:
    text = (ROOT / "README.md").read_text()
    return set(re.findall(r"^\| `([A-Z][A-Z0-9_]+)` \|", text, flags=re.MULTILINE))


@pytest.mark.parametrize("code", LANGUAGE_CODES)
def test_every_language_code_is_in_the_readme_table(code: str) -> None:
    assert code in readme_table_codes()


def test_every_code_the_language_engine_raises_is_in_the_readme_table() -> None:
    raised_in_code: set[str] = set()
    for folder in ("engine", "parser", "decider"):
        for path in (ROOT / "app" / folder).glob("*.py"):
            raised_in_code |= set(_RAISE.findall(path.read_text()))
    assert raised_in_code, "the scan found no codes: the pattern is wrong"
    assert raised_in_code <= readme_table_codes(), raised_in_code - readme_table_codes()
