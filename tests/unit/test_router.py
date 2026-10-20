"""Rule fast path (router): only exact, simple commands; everything else goes to the LLM."""

import pytest

from app.engine.models import Intent, TimeTarget
from app.parser import timeexpr
from app.parser.router import route


def _only_intent(text: str) -> Intent:
    result = route(text)
    assert result is not None, f"{text!r} should be routed by rules"
    assert len(result.intents) == 1
    return result.intents[0]


@pytest.mark.parametrize("text", ["undo", "Undo", "undo that", "Undo.", "  undo  "])
def test_undo(text: str) -> None:
    assert _only_intent(text).op == "undo"


@pytest.mark.parametrize("text", ["redo", "Redo that", "redo!"])
def test_redo(text: str) -> None:
    assert _only_intent(text).op == "redo"


@pytest.mark.parametrize("text", ["render", "Render", "render it", "export"])
def test_render(text: str) -> None:
    assert _only_intent(text).op == "render"


@pytest.mark.parametrize("verb", ["cut", "remove", "delete"])
def test_cut_a_range(verb: str) -> None:
    intent = _only_intent(f"{verb} 0:30-0:40")
    assert intent.op == "cut"
    assert intent.target == TimeTarget(time_text="0:30-0:40")


def test_cut_keeps_the_capitalised_brief_example() -> None:
    intent = _only_intent("Remove 0:30-0:40")
    assert intent.op == "cut"
    assert intent.target == TimeTarget(time_text="0:30-0:40")


def test_cut_from_to() -> None:
    intent = _only_intent("cut from 1:00 to 1:30")
    assert intent.op == "cut"
    assert intent.target == TimeTarget(time_text="from 1:00 to 1:30")


def test_mute_a_range() -> None:
    intent = _only_intent("mute 1:05 to 1:07")
    assert intent.op == "mute"
    assert intent.target == TimeTarget(time_text="1:05 to 1:07")


def test_the_time_text_is_copied_not_converted() -> None:
    intent = _only_intent("cut 0:30-0:40")
    assert isinstance(intent.target, TimeTarget)
    assert intent.target.time_text == "0:30-0:40"
    assert intent.factor is None


@pytest.mark.parametrize(
    "text",
    [
        "cut the part about pricing",
        "cut 0:30-0:40 and add a caption at 1:00",
        "cut 80 seconds",
        "undo the caption",
        "undo the last two",
        "redo the cut",
        "render at 720p",
        "cut the first 30 seconds",  # not "A-B": left to the LLM + timeexpr
        "mute the intro",
        "cut 0:30-0:40 please make it quick",
        "cut 0:30",
        "",
        "   ",
    ],
)
def test_everything_else_goes_to_the_llm(text: str) -> None:
    assert route(text) is None


def test_original_basis_is_kept_so_the_resolver_can_see_it() -> None:
    text = "remove 0:30-0:40 in the original"
    # the instruction has extra words after the range, so the router hands it to the LLM...
    assert route(text) is None
    # ...and timeexpr still reads the basis from the whole instruction, which the resolver passes in
    assert timeexpr.parse(text)[0].basis == "original"


@pytest.mark.parametrize(
    "text",
    [
        "auto caption",
        "Auto-caption",
        "auto-caption the video",
        "Auto caption the whole video.",
        "add captions to the whole video",
        "add subtitles",
        "caption the whole video",
        "caption everything",
    ],
)
def test_auto_caption(text: str) -> None:
    intent = _only_intent(text)
    assert intent.op == "auto_caption"
    assert intent.target is None


@pytest.mark.parametrize("text", ["caption that", "add a caption", "caption the intro"])
def test_a_caption_with_a_place_or_text_goes_to_the_llm(text: str) -> None:
    assert route(text) is None
