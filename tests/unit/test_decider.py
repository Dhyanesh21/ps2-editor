"""The decider: yes_no, pick_one and score, as a rule-based mock and as an LLM adapter.

Answers are IDs (option ids, candidate ids), never labels or positions.
"""

from typing import Any

import pytest
from pydantic import SecretStr

from app.decider import LlmDecider, MockDecider, get_decider
from app.engine.models import Option
from app.engine.validator import LanguageError
from app.parser.config import LlmSettings
from app.parser.llm import GroqClient
from tests.fixtures.llm import FakePost, FakeSleep, chat_reply

OPTIONS = [
    Option(option_id="o_w_0010_w_0020", label="0:42 'our pricing is simple'"),
    Option(option_id="o_w_0100_w_0110", label="1:55 'pricing for teams'"),
    Option(option_id="o_w_0200_w_0210", label="3:10 'pricing at the end'"),
]


# ---------------- mock ----------------
@pytest.mark.parametrize(
    "text", ["yes", "Yes.", "yeah do it", "sure", "ok", "okay", "go ahead", "yep", "do it"]
)
def test_mock_yes(text: str) -> None:
    assert MockDecider().yes_no("Cut again?", text) is True


@pytest.mark.parametrize("text", ["no", "No!", "nope", "don't", "cancel", "leave it", "stop"])
def test_mock_no(text: str) -> None:
    assert MockDecider().yes_no("Cut again?", text) is False


@pytest.mark.parametrize("text", ["", "banana", "maybe", "yes no", "cut the intro"])
def test_mock_yes_no_unclear_is_none(text: str) -> None:
    assert MockDecider().yes_no("Cut again?", text) is None


@pytest.mark.parametrize(
    ("text", "want"),
    [
        ("the second one", "o_w_0100_w_0110"),
        ("second", "o_w_0100_w_0110"),
        ("2", "o_w_0100_w_0110"),
        ("2nd", "o_w_0100_w_0110"),
        ("the first", "o_w_0010_w_0020"),
        ("last", "o_w_0200_w_0210"),
        ("the last one", "o_w_0200_w_0210"),
        ("third", "o_w_0200_w_0210"),
        ("1:55 'PRICING for teams'", "o_w_0100_w_0110"),  # the label, any case
    ],
)
def test_mock_pick_one(text: str, want: str) -> None:
    assert MockDecider().pick_one(text, OPTIONS) == want


@pytest.mark.parametrize("text", ["", "banana", "the fourth one", "7", "the one with cats"])
def test_mock_pick_one_no_match_is_none(text: str) -> None:
    assert MockDecider().pick_one(text, OPTIONS) is None


def test_mock_pick_one_with_no_options_is_none() -> None:
    assert MockDecider().pick_one("the first", []) is None


CANDIDATES = [
    ("s_1", "so hello everyone and welcome back"),
    ("s_2", "the cost of the plan is nine dollars"),
    ("s_3", "thanks for watching see you next time"),
]


def test_mock_score_finds_the_cost_sentence_for_price() -> None:
    scores = MockDecider().score("price", CANDIDATES)
    assert set(scores) == {"s_1", "s_2", "s_3"}
    assert scores["s_2"] >= 0.7
    assert scores["s_1"] < 0.7
    assert scores["s_3"] < 0.7
    assert all(0.0 <= v <= 1.0 for v in scores.values())


def test_mock_score_exact_word_beats_a_synonym() -> None:
    both = [("a", "the price is low"), ("b", "the cost is low")]
    scores = MockDecider().score("price", both)
    assert scores["a"] > scores["b"] >= 0.7


def test_mock_score_nothing_in_common_is_zero() -> None:
    assert MockDecider().score("pricing", [("x", "good morning")]) == {"x": 0.0}


FILLER_ITEMS = [
    ("w_0010", "it was, [like,] fast."),
    ("w_0005", "I [like] tea."),
    ("w_0013", "Er, [you know.]"),
]


def test_mock_yes_no_many_says_yes_when_punctuation_follows_the_phrase() -> None:
    said = MockDecider().yes_no_many("Is it a filler?", FILLER_ITEMS)
    assert said == {"w_0010": True, "w_0005": False, "w_0013": True}


def test_mock_yes_no_many_without_a_marked_phrase_is_unclear() -> None:
    assert MockDecider().yes_no_many("q", [("a", "no brackets here")]) == {"a": None}


# ---------------- LLM adapter (fake transport) ----------------
def llm(post: FakePost) -> LlmDecider:
    client = GroqClient("gsk-key", post=post, sleep=FakeSleep())
    return LlmDecider(client, model="big")


def test_llm_pick_one_returns_an_option_id() -> None:
    post = FakePost(chat_reply({"option_id": "o_w_0100_w_0110"}))
    assert llm(post).pick_one("the one about teams", OPTIONS) == "o_w_0100_w_0110"


def test_llm_pick_one_rejects_an_id_that_is_not_an_option() -> None:
    post = FakePost(chat_reply({"option_id": "o_made_up"}))
    assert llm(post).pick_one("whatever", OPTIONS) is None


def test_llm_pick_one_null_is_none() -> None:
    post = FakePost(chat_reply({"option_id": None}))
    assert llm(post).pick_one("whatever", OPTIONS) is None


def test_llm_sends_a_strict_schema_and_the_option_ids() -> None:
    post = FakePost(chat_reply({"option_id": None}))
    llm(post).pick_one("the second", OPTIONS)
    body: dict[str, Any] = post.bodies[0]
    assert body["model"] == "big"
    schema = body["response_format"]["json_schema"]
    assert schema["strict"] is True
    assert schema["schema"]["additionalProperties"] is False
    assert schema["schema"]["required"] == ["option_id"]
    assert "o_w_0100_w_0110" in body["messages"][1]["content"]


@pytest.mark.parametrize(("answer", "want"), [("yes", True), ("no", False), ("unclear", None)])
def test_llm_yes_no(answer: str, want: bool | None) -> None:
    post = FakePost(chat_reply({"answer": answer}))
    assert llm(post).yes_no("Cut again?", "sure") is want


def test_llm_score_clips_ignores_unknown_ids_and_fills_missing() -> None:
    reply = {"scores": [{"id": "s_2", "score": 1.7}, {"id": "ghost", "score": 0.9}]}
    post = FakePost(chat_reply(reply))
    assert llm(post).score("price", CANDIDATES) == {"s_1": 0.0, "s_2": 1.0, "s_3": 0.0}


def test_llm_garbage_answer_is_unclear_not_an_error() -> None:
    post = FakePost(chat_reply("not json"), chat_reply("not json"), chat_reply("not json"))
    d = llm(post)
    assert d.pick_one("x", OPTIONS) is None
    assert d.yes_no("q", "x") is None
    assert d.score("price", CANDIDATES) == {"s_1": 0.0, "s_2": 0.0, "s_3": 0.0}


def test_llm_yes_no_many_is_one_call_for_every_item() -> None:
    reply = {
        "answers": [
            {"id": "w_0010", "answer": "yes"},
            {"id": "w_0005", "answer": "no"},
            {"id": "ghost", "answer": "yes"},
        ]
    }
    post = FakePost(chat_reply(reply))
    said = llm(post).yes_no_many("Is it a filler?", FILLER_ITEMS)
    assert said == {"w_0010": True, "w_0005": False, "w_0013": None}  # missing -> unclear
    assert len(post.bodies) == 1
    content = post.bodies[0]["messages"][1]["content"]
    assert "Is it a filler?" in content
    assert all(item_id in content and text in content for item_id, text in FILLER_ITEMS)
    schema = post.bodies[0]["response_format"]["json_schema"]
    assert schema["strict"] is True


def test_llm_yes_no_many_garbage_is_all_unclear() -> None:
    post = FakePost(chat_reply("not json"))
    said = llm(post).yes_no_many("q", FILLER_ITEMS)
    assert said == {"w_0010": None, "w_0005": None, "w_0013": None}


def test_yes_no_many_with_no_items_makes_no_call() -> None:
    post = FakePost()
    assert llm(post).yes_no_many("q", []) == {}
    assert post.bodies == []


def test_llm_outage_is_provider_unavailable() -> None:
    with pytest.raises(LanguageError) as error:
        llm(FakePost((503, b"down"))).pick_one("x", OPTIONS)
    assert error.value.code == "PROVIDER_UNAVAILABLE"


# ---------------- selection ----------------
def test_no_key_picks_the_mock() -> None:
    # llm_provider is set too: in the container .env sets LLM_PROVIDER, and the test must not read it
    settings = LlmSettings(llm_provider="", groq_api_key=SecretStr(""))
    assert isinstance(get_decider(settings), MockDecider)


def test_a_key_picks_the_llm_decider() -> None:
    assert isinstance(get_decider(LlmSettings(groq_api_key=SecretStr("gsk-key"))), LlmDecider)


def test_provider_mock_wins_over_a_key() -> None:
    settings = LlmSettings(llm_provider="mock", groq_api_key=SecretStr("gsk-key"))
    assert isinstance(get_decider(settings), MockDecider)


def test_the_decider_uses_the_same_configured_provider_as_the_parser() -> None:
    """ADR-0015: one rule picks the provider, so the decider can never call a different one."""
    settings = LlmSettings(
        llm_provider="openai_compat",
        llm_base_url="https://llm.example/v1/chat/completions",
        llm_api_key=SecretStr("other-provider-key-456"),
        groq_api_key=SecretStr("gsk-key"),
    )
    post = FakePost(chat_reply({"option_id": "o_w_0100_w_0110"}))
    get_decider(settings, post=post, sleep=FakeSleep()).pick_one("Which one?", OPTIONS)
    url, headers, _ = post.calls[0]
    assert url == "https://llm.example/v1/chat/completions"
    assert headers["Authorization"] == "Bearer other-provider-key-456"


def test_an_unknown_provider_is_refused_by_the_decider_too() -> None:
    with pytest.raises(ValueError, match="openai_compat"):
        get_decider(LlmSettings(llm_provider="skynet", llm_api_key=SecretStr("k-123")))
