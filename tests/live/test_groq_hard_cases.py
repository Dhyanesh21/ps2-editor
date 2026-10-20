"""Live checks for two prompt rules found by sessions/hard_04.yaml, NOT graded sessions: the REAL
Groq parser, asked several times (no cache), with the exact context the session sent.

Live 2026-10-20: "Make it bigger" with no caption came back not_an_edit, and "Add background
music" after one cut came back with target music_ref "the music". Both broke the answer the user
should see (NOTHING_TO_TARGET; music added).

Skipped unless LIVE=1 and GROQ_API_KEY is set (make test blanks the key, so it never runs there):

    docker compose exec -e LIVE=1 api pytest tests/live/test_groq_hard_cases.py -m live -s

LIVE_TRIES (default 3) is how many times each instruction is sent. The key is read from the
environment only and never written anywhere.
"""

import os

import pytest

from app.engine.models import ContextGroup, ParseContext
from app.parser.config import LlmSettings
from app.parser.llm import GroqParser, get_parser

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(
        os.environ.get("LIVE") != "1" or not os.environ.get("GROQ_API_KEY"),
        reason="live only: LIVE=1 and GROQ_API_KEY",
    ),
]

TRIES = int(os.environ.get("LIVE_TRIES", "3"))
SPEAKERS = ["speaker_1"]  # Clip A, as the session saw it


def live() -> GroqParser:
    parser = get_parser(LlmSettings())  # no cache: every call asks the model
    assert isinstance(parser, GroqParser), "LLM_PROVIDER must be groq (or empty with a key)"
    return parser


def test_make_it_bigger_with_no_caption_is_a_style_edit_on_it() -> None:
    context = ParseContext(duration_ms=222_800, captions=[], groups=[], speakers=SPEAKERS)
    parser = live()
    seen = []
    for _ in range(TRIES):
        [intent] = parser.parse("Make it bigger", context).intents
        seen.append(intent.model_dump(mode="json", include={"op", "target", "style"}))
    print(seen)
    for got in seen:
        assert got["op"] == "style_caption"
        assert got["target"]["kind"] == "caption_ref"
        assert got["style"]["size"] == "bigger"


def test_add_background_music_names_no_existing_music() -> None:
    cut = ContextGroup(group_id="g_0001", instruction="Remove 2:00-2:10", enabled=True)
    context = ParseContext(duration_ms=212_867, captions=[], groups=[cut], speakers=SPEAKERS)
    parser = live()
    seen = []
    for _ in range(TRIES):
        [intent] = parser.parse("Add background music", context).intents
        seen.append(intent.model_dump(mode="json", include={"op", "target", "music_source"}))
    print(seen)
    for got in seen:
        assert got["op"] == "music"
        assert got["target"] is None or got["target"]["kind"] == "whole_video"
