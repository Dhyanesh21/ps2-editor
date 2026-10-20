"""The LLM parser adapters: Groq (fake transport), the mock, the cache and the selection rule."""

import hashlib
import json
from pathlib import Path

import pytest
from pydantic import SecretStr

from app.db import init_db, make_engine
from app.engine.models import ContextCaption, ContextGroup, ParseContext, ParseResult, TimeTarget
from app.engine.validator import LanguageError
from app.parser.cache import DbParseCache, MemoryParseCache, cache_key, context_version
from app.parser.config import LlmSettings
from app.parser.llm import (
    SYSTEM_PROMPT,
    CachedParser,
    GroqClient,
    GroqParser,
    MockParser,
    UsageMeter,
    get_parser,
)
from tests.fixtures.llm import FakePost, FakeSleep, chat_reply, intent_dict, time_target

SECRET = "gsk-test-secret-123"
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "parses"


def ctx(duration_ms: int = 300_000) -> ParseContext:
    return ParseContext(
        duration_ms=duration_ms,
        captions=[ContextCaption(caption_id="cap_0001", text="Welcome!")],
        groups=[ContextGroup(group_id="g_0001", instruction="cut 0:30-0:40", enabled=True)],
        speakers=["speaker_1"],
    )


GOOD = {"intents": [intent_dict("cut", target=time_target("the first 30 seconds"))]}


def parser(post: FakePost, sleep: FakeSleep | None = None) -> GroqParser:
    client = GroqClient(SECRET, post=post, sleep=sleep or FakeSleep(), backoff_s=0.5)
    return GroqParser(client, model="big", fallback_model="small")


# ---------------- Groq adapter ----------------
def test_groq_returns_the_parsed_intents() -> None:
    post = FakePost(chat_reply(GOOD))
    result = parser(post).parse("cut the first 30 seconds", ctx())
    assert result.intents[0].op == "cut"
    assert result.intents[0].target == TimeTarget(time_text="the first 30 seconds")


def test_request_uses_strict_structured_outputs_and_the_primary_model() -> None:
    post = FakePost(chat_reply(GOOD))
    parser(post).parse("cut the first 30 seconds", ctx())
    url, _, body = post.calls[0]
    assert url == "https://api.groq.com/openai/v1/chat/completions"
    assert body["model"] == "big"
    schema = body["response_format"]["json_schema"]
    assert body["response_format"]["type"] == "json_schema"
    assert schema["strict"] is True
    assert schema["schema"]["additionalProperties"] is False


def test_the_model_sees_the_instruction_and_context_but_the_prompt_forbids_times() -> None:
    post = FakePost(chat_reply(GOOD))
    parser(post).parse("cut the first 30 seconds", ctx())
    messages = post.bodies[0]["messages"]
    assert messages[0]["role"] == "system"
    assert "never convert" in messages[0]["content"].lower()
    assert "cut the first 30 seconds" in messages[1]["content"]
    assert "Welcome!" in messages[1]["content"]


def test_the_prompt_says_a_restore_names_a_past_edit_never_a_time() -> None:
    """Live 2026-10-19, after a cache flush: Groq read "Actually, put the intro back" as
    restore + time 'the first 30 seconds' (copied from the edit list), which a restore cannot
    use. The rule now says what a restore's target is."""
    rule = " ".join(SYSTEM_PROMPT.split("- restore:")[1].split("\n- ")[0].split())
    assert "edit_ref" in rule and "never a time" in rule


def test_the_key_is_only_in_the_authorization_header() -> None:
    post = FakePost(chat_reply(GOOD))
    p = parser(post)
    p.parse("cut the first 30 seconds", ctx())
    _, headers, body = post.calls[0]
    assert headers["Authorization"] == f"Bearer {SECRET}"
    assert SECRET not in json.dumps(body)
    assert SECRET not in repr(p) + repr(p._client)


def test_every_request_sends_its_own_user_agent() -> None:
    # Found by the first live run: without one, Groq's front door (Cloudflare) answers
    # "403 error code: 1010" to Python's default Python-urllib agent, before auth is even checked.
    post = FakePost(chat_reply(GOOD))
    parser(post).parse("cut the first 30 seconds", ctx())
    agent = post.calls[0][1].get("User-Agent", "")
    assert agent and "python-urllib" not in agent.lower()
    assert SECRET not in agent


def test_invalid_json_then_valid_retries_once_with_the_fallback_model() -> None:
    post = FakePost(chat_reply("this is not json"), chat_reply(GOOD))
    result = parser(post).parse("cut the first 30 seconds", ctx())
    assert result.intents[0].op == "cut"
    assert [b["model"] for b in post.bodies] == ["big", "small"]


def test_a_reply_that_breaks_the_schema_counts_as_invalid() -> None:
    bad = {"intents": [intent_dict("cut", surprise=1)]}
    post = FakePost(chat_reply(bad), chat_reply(GOOD))
    assert parser(post).parse("cut", ctx()).intents[0].op == "cut"
    assert len(post.calls) == 2


def test_invalid_twice_is_parse_failed() -> None:
    post = FakePost(chat_reply("nope"), chat_reply("still nope"))
    with pytest.raises(LanguageError) as error:
        parser(post).parse("cut", ctx())
    assert error.value.code == "PARSE_FAILED"
    assert len(post.calls) == 2  # one retry, no more


def test_groqs_json_validate_failed_400_counts_as_invalid_output() -> None:
    failed = (400, json.dumps({"error": {"code": "json_validate_failed"}}).encode())
    post = FakePost(failed, chat_reply(GOOD))
    assert parser(post).parse("cut", ctx()).intents[0].op == "cut"


def test_429_backs_off_once_then_succeeds_on_the_same_model() -> None:
    sleep = FakeSleep()
    post = FakePost((429, b"{}"), chat_reply(GOOD))
    parser(post, sleep).parse("cut", ctx())
    assert sleep.calls == [0.5]
    assert [b["model"] for b in post.bodies] == ["big", "big"]


def test_429_twice_is_provider_unavailable_after_one_backoff() -> None:
    sleep = FakeSleep()
    post = FakePost((429, b"{}"), (429, b"{}"))
    with pytest.raises(LanguageError) as error:
        parser(post, sleep).parse("cut", ctx())
    assert error.value.code == "PROVIDER_UNAVAILABLE"
    assert sleep.calls == [0.5]
    assert len(post.calls) == 2


@pytest.mark.parametrize(
    "response", [(500, b"oops"), (503, b"{}"), OSError("refused"), (401, b"{}"), (404, b"{}")]
)
def test_outages_and_rejections_are_provider_unavailable(response: tuple[int, bytes]) -> None:
    sleep = FakeSleep()
    with pytest.raises(LanguageError) as error:
        parser(FakePost(response), sleep).parse("cut", ctx())
    assert error.value.code == "PROVIDER_UNAVAILABLE"
    assert sleep.calls == []
    assert SECRET not in error.value.message


# Groq's real 400 on 2026-10-20 (7.6): our strict schema had two string enums in one union
SCHEMA_REFUSED = json.dumps(
    {
        "error": {
            "message": "invalid JSON schema for response_format: 'parse': /$defs/TopicTarget/"
            "properties/speaker/anyOf: duplicate primitive types across branches are ambiguous",
            "type": "invalid_request_error",
            "param": "response_format",
            "schema_path": "/$defs/TopicTarget/properties/speaker/anyOf",
            "schema_code": "duplicate_primitive_types",
        }
    }
).encode()
# a 400 that has nothing to do with the schema
OTHER_400 = json.dumps(
    {
        "error": {
            "message": "Please reduce the length of the messages or completion. 'Cut the...'",
            "type": "invalid_request_error",
            "code": "context_length_exceeded",
            "param": "messages",
        }
    }
).encode()


def rejected(response: tuple[int, bytes]) -> tuple[LanguageError, FakePost, FakeSleep]:
    sleep = FakeSleep()
    post = FakePost(response, chat_reply(GOOD))
    with pytest.raises(LanguageError) as error:
        parser(post, sleep).parse("cut", ctx())
    return error.value, post, sleep


def test_a_400_is_llm_request_rejected_and_never_retried() -> None:
    """Live 2026-10-20: Groq refused our schema with a 400 and every parse came back as
    PROVIDER_UNAVAILABLE ("busy or down"), so the runner waited it out and sent it 4 times."""
    error, post, sleep = rejected((400, SCHEMA_REFUSED))
    assert error.code == "LLM_REQUEST_REJECTED"
    assert len(post.calls) == 1  # no retry on the fallback model
    assert sleep.calls == []  # no backoff: it is not a rate limit


def test_a_400_says_what_groq_objected_to() -> None:
    error, _, _ = rejected((400, SCHEMA_REFUSED))
    for detail in (
        "HTTP 400",
        "invalid_request_error",
        "duplicate_primitive_types",
        "response_format",
        "/$defs/TopicTarget/properties/speaker/anyOf",
    ):
        assert detail in error.message
    assert "ambiguous" not in error.message  # Groq's free text stays out of the answer
    assert SECRET not in error.message


def test_a_400_that_is_not_about_the_schema_makes_no_schema_claim() -> None:
    error, post, _ = rejected((400, OTHER_400))
    assert error.code == "LLM_REQUEST_REJECTED"
    assert "context_length_exceeded" in error.message and "messages" in error.message
    assert "schema" not in error.message.lower()
    assert "Cut the" not in error.message  # the echoed request is not passed on
    assert len(post.calls) == 1


def test_a_400_without_a_json_body_still_says_it_was_refused() -> None:
    error, _, _ = rejected((400, b"<html>bad request</html>"))
    assert error.code == "LLM_REQUEST_REJECTED"
    assert "HTTP 400" in error.message and "no details given" in error.message


def test_only_plain_machine_values_are_quoted() -> None:
    odd = json.dumps({"error": {"code": "<script>alert(1)</script>", "param": "a b"}}).encode()
    error, _, _ = rejected((400, odd))
    assert "<" not in error.message and "a b" not in error.message


def test_groqs_free_text_goes_to_the_log_not_the_answer(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level("WARNING", logger="app.parser.llm"):
        rejected((400, SCHEMA_REFUSED))
    (record,) = [r for r in caplog.records if r.name == "app.parser.llm"]
    assert "duplicate primitive types across branches" in record.getMessage()
    assert SECRET not in record.getMessage()


# ---------------- mock ----------------
def write_fixture(folder: Path, name: str, instruction: str, result: dict[str, object]) -> None:
    (folder / f"{name}.json").write_text(json.dumps({"instruction": instruction, "result": result}))


def test_mock_replays_a_fixture_ignoring_case_spacing_and_end_punctuation(tmp_path: Path) -> None:
    write_fixture(tmp_path, "a", "Cut the part about pricing", GOOD)
    mock = MockParser(tmp_path)
    assert mock.parse("  cut the  PART about pricing. ", ctx()).intents[0].op == "cut"


def test_mock_unknown_instruction_is_parse_failed(tmp_path: Path) -> None:
    with pytest.raises(LanguageError) as error:
        MockParser(tmp_path).parse("something never recorded", ctx())
    assert error.value.code == "PARSE_FAILED"


def test_mock_rejects_a_fixture_that_is_not_a_valid_parse(tmp_path: Path) -> None:
    write_fixture(tmp_path, "bad", "x", {"intents": []})
    with pytest.raises(ValueError, match="bad.json"):
        MockParser(tmp_path)


def test_mock_rejects_two_fixtures_for_one_instruction(tmp_path: Path) -> None:
    write_fixture(tmp_path, "a", "cut it", GOOD)
    write_fixture(tmp_path, "b", "Cut it.", GOOD)
    with pytest.raises(ValueError, match="twice"):
        MockParser(tmp_path)


def test_every_checked_in_fixture_is_a_valid_parse() -> None:
    files = sorted(FIXTURES.glob("*.json"))
    assert len(files) >= 5
    mock = MockParser(FIXTURES)
    for path in files:
        saved = json.loads(path.read_text())
        assert mock.parse(saved["instruction"], ctx()) == ParseResult.model_validate(
            saved["result"]
        )


# ---------------- cache ----------------
class Counting:
    def __init__(self) -> None:
        self.calls = 0

    def parse(self, instruction: str, context: ParseContext) -> ParseResult:
        self.calls += 1
        return ParseResult.model_validate(GOOD)


def test_cache_key_is_sha256_of_instruction_plus_context_version() -> None:
    expected = hashlib.sha256(("cut it" + context_version(ctx())).encode()).hexdigest()
    assert cache_key("cut it", ctx()) == expected


def test_cache_hit_makes_no_second_call() -> None:
    inner = Counting()
    cached = CachedParser(inner, MemoryParseCache())
    first = cached.parse("cut it", ctx())
    second = cached.parse("cut it", ctx())
    assert first == second
    assert inner.calls == 1


def test_cache_key_changes_when_the_context_changes() -> None:
    inner = Counting()
    cached = CachedParser(inner, MemoryParseCache())
    cached.parse("cut it", ctx(300_000))
    cached.parse("cut it", ctx(240_000))
    assert inner.calls == 2
    assert cache_key("cut it", ctx(300_000)) != cache_key("cut it", ctx(240_000))


def test_a_failed_parse_is_not_cached() -> None:
    class Failing:
        calls = 0

        def parse(self, instruction: str, context: ParseContext) -> ParseResult:
            Failing.calls += 1
            raise LanguageError("PARSE_FAILED", "x")

    cached = CachedParser(Failing(), MemoryParseCache())
    for _ in range(2):
        with pytest.raises(LanguageError):
            cached.parse("cut it", ctx())
    assert Failing.calls == 2


def test_db_cache_round_trips_and_overwrites() -> None:
    engine = make_engine("sqlite://")
    init_db(engine)
    from sqlalchemy.orm import sessionmaker

    cache = DbParseCache(sessionmaker(engine, expire_on_commit=False))
    assert cache.get("k" * 64) is None
    cache.set("k" * 64, GOOD)
    cache.set("k" * 64, GOOD)  # same key twice must not raise
    assert cache.get("k" * 64) == GOOD


# ---------------- selection ----------------
def test_no_key_and_no_provider_picks_the_mock() -> None:
    settings = LlmSettings(llm_provider="", groq_api_key=SecretStr(""))
    assert isinstance(get_parser(settings), MockParser)


def test_a_key_picks_groq_with_the_configured_models() -> None:
    settings = LlmSettings(llm_provider="", groq_api_key=SecretStr(SECRET))
    chosen = get_parser(settings)
    assert isinstance(chosen, GroqParser)
    assert (chosen.model, chosen.fallback_model) == ("openai/gpt-oss-120b", "openai/gpt-oss-20b")


def test_provider_mock_wins_over_a_key() -> None:
    settings = LlmSettings(llm_provider="mock", groq_api_key=SecretStr(SECRET))
    assert isinstance(get_parser(settings), MockParser)


def test_provider_groq_without_a_key_is_provider_unavailable() -> None:
    settings = LlmSettings(llm_provider="groq", groq_api_key=SecretStr(""))
    with pytest.raises(LanguageError) as error:
        get_parser(settings)
    assert error.value.code == "PROVIDER_UNAVAILABLE"


def test_unknown_provider_is_a_config_error() -> None:
    with pytest.raises(ValueError, match="LLM_PROVIDER"):
        get_parser(LlmSettings(llm_provider="skynet"))


# ---------------- any OpenAI-compatible provider, by .env alone (ADR-0015) ----------------
OTHER_URL = "https://llm.example/v1/chat/completions"
OTHER_KEY = "other-provider-key-456"
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"


def llm_settings(
    provider: str = "", base_url: str = "", api_key: str = "", groq_key: str = "", **kw: str
) -> LlmSettings:
    """Every LLM field given, so the environment (the container's .env) never leaks in."""
    return LlmSettings(
        llm_provider=provider,
        llm_base_url=base_url,
        llm_api_key=SecretStr(api_key),
        groq_api_key=SecretStr(groq_key),
        **kw,  # type: ignore[arg-type]
    )


def sent(settings: LlmSettings) -> tuple[str, dict[str, str], dict[str, object]]:
    post = FakePost(chat_reply(GOOD))
    get_parser(settings, post=post, sleep=FakeSleep()).parse("cut the first 30 seconds", ctx())
    return post.calls[0]


def test_openai_compat_sends_to_the_configured_url_with_the_configured_key() -> None:
    url, headers, body = sent(
        llm_settings("openai_compat", OTHER_URL, OTHER_KEY, llm_model="vendor-model-1")
    )
    assert url == OTHER_URL
    assert headers["Authorization"] == f"Bearer {OTHER_KEY}"
    assert OTHER_KEY not in json.dumps(body)
    assert body["model"] == "vendor-model-1"


def test_llm_api_key_wins_over_groq_api_key() -> None:
    _, headers, _ = sent(llm_settings("groq", api_key=OTHER_KEY, groq_key=SECRET))
    assert headers["Authorization"] == f"Bearer {OTHER_KEY}"


def test_groq_api_key_alone_is_todays_groq_setup() -> None:
    settings = llm_settings(groq_key=SECRET)
    assert settings.provider() == "groq"
    url, headers, _ = sent(settings)
    assert (url, headers["Authorization"]) == (GROQ_URL, f"Bearer {SECRET}")


def test_a_key_and_a_base_url_with_no_provider_named_is_openai_compat() -> None:
    settings = llm_settings(base_url=OTHER_URL, api_key=OTHER_KEY)
    assert settings.provider() == "openai_compat"
    assert sent(settings)[0] == OTHER_URL


def test_a_base_url_without_any_key_is_still_the_mock() -> None:
    assert isinstance(get_parser(llm_settings(base_url=OTHER_URL)), MockParser)


def test_openai_compat_without_a_base_url_is_a_config_error() -> None:
    with pytest.raises(ValueError, match="LLM_BASE_URL"):
        get_parser(llm_settings("openai_compat", api_key=OTHER_KEY))


def test_openai_compat_without_a_key_is_provider_unavailable() -> None:
    with pytest.raises(LanguageError) as error:
        get_parser(llm_settings("openai_compat", OTHER_URL))
    assert error.value.code == "PROVIDER_UNAVAILABLE"
    assert "LLM_API_KEY" in error.value.message


def test_an_unknown_provider_names_the_three_choices() -> None:
    with pytest.raises(ValueError) as error:
        get_parser(llm_settings("skynet", api_key=OTHER_KEY))
    assert all(name in str(error.value) for name in ("groq", "openai_compat", "mock"))


def test_the_licence_is_groqs_for_groq_and_declared_or_flagged_otherwise() -> None:
    assert "Groq Services Agreement" in llm_settings(groq_key=SECRET).licence()
    other = llm_settings("openai_compat", OTHER_URL, OTHER_KEY, llm_licence="Vendor terms v2")
    assert other.licence() == "Vendor terms v2"
    assert "not declared" in llm_settings("openai_compat", OTHER_URL, OTHER_KEY).licence()


def test_a_cache_wraps_whatever_was_chosen() -> None:
    settings = LlmSettings(llm_provider="", groq_api_key=SecretStr(""))
    assert isinstance(get_parser(settings, cache=MemoryParseCache()), CachedParser)


def test_settings_never_show_the_key() -> None:
    assert SECRET not in repr(LlmSettings(groq_api_key=SecretStr(SECRET)))


def test_blank_model_names_from_env_example_mean_the_defaults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LLM_MODEL", "")
    monkeypatch.setenv("LLM_FALLBACK_MODEL", "")
    settings = LlmSettings()
    assert settings.llm_model == "openai/gpt-oss-120b"
    assert settings.llm_fallback_model == "openai/gpt-oss-20b"


# --- token use (I9): what each model was billed for --------------------------------------
USAGE = {"prompt_tokens": 1200, "completion_tokens": 80, "total_tokens": 1280}


def metered(post: FakePost, meter: UsageMeter) -> GroqParser:
    client = GroqClient(SECRET, post=post, sleep=FakeSleep(), meter=meter)
    return GroqParser(client, model="openai/gpt-oss-120b", fallback_model="openai/gpt-oss-20b")


def test_the_client_counts_each_model_s_calls_and_tokens() -> None:
    meter = UsageMeter()
    post = FakePost(chat_reply("not json", usage=USAGE), chat_reply(GOOD, usage=USAGE))
    metered(post, meter).parse("cut the first 30 seconds", ctx())

    assert meter.by_model == {  # the bad answer was billed too, and is counted under its model
        "openai/gpt-oss-120b": {"calls": 1, "prompt_tokens": 1200, "completion_tokens": 80},
        "openai/gpt-oss-20b": {"calls": 1, "prompt_tokens": 1200, "completion_tokens": 80},
    }


def test_a_rate_limited_reply_is_not_counted() -> None:
    meter = UsageMeter()
    post = FakePost((429, b"slow down"), chat_reply(GOOD, usage=USAGE))
    metered(post, meter).parse("cut the first 30 seconds", ctx())

    assert meter.by_model["openai/gpt-oss-120b"]["calls"] == 1


def test_a_reply_without_usage_counts_the_call_and_no_tokens() -> None:
    meter = UsageMeter()
    metered(FakePost(chat_reply(GOOD)), meter).parse("cut the first 30 seconds", ctx())

    assert meter.by_model == {
        "openai/gpt-oss-120b": {"calls": 1, "prompt_tokens": 0, "completion_tokens": 0}
    }


def test_usage_adds_up_across_instructions() -> None:
    from app.parser.llm import add_usage

    first = {"m": {"calls": 1, "prompt_tokens": 10, "completion_tokens": 2}}
    second = {
        "m": {"calls": 2, "prompt_tokens": 5, "completion_tokens": 1},
        "n": {"calls": 1, "prompt_tokens": 1, "completion_tokens": 1},
    }
    assert add_usage(first, second) == {
        "m": {"calls": 3, "prompt_tokens": 15, "completion_tokens": 3},
        "n": {"calls": 1, "prompt_tokens": 1, "completion_tokens": 1},
    }


def test_prices_are_read_from_one_setting() -> None:
    settings = LlmSettings(_env_file=None, llm_usd_per_mtok="a=0.15/0.60, b/c=0.075/0.30")
    assert settings.prices() == {"a": (0.15, 0.60), "b/c": (0.075, 0.30)}
    assert LlmSettings(_env_file=None).prices() == {
        "openai/gpt-oss-120b": (0.15, 0.60),
        "openai/gpt-oss-20b": (0.075, 0.30),
    }


def test_groq_s_own_schema_rejection_is_billed_and_counted() -> None:
    meter = UsageMeter()
    rejected = (
        400,
        json.dumps({"error": {"code": "json_validate_failed"}, "usage": USAGE}).encode(),
    )
    metered(FakePost(rejected, chat_reply(GOOD, usage=USAGE)), meter).parse("cut", ctx())

    assert meter.by_model["openai/gpt-oss-120b"] == {
        "calls": 1, "prompt_tokens": 1200, "completion_tokens": 80,
    }  # fmt: skip
    assert meter.by_model["openai/gpt-oss-20b"]["calls"] == 1


def _rule(name: str) -> str:
    return " ".join(SYSTEM_PROMPT.split(f"- {name}:")[1].split("\n- ")[0].split())


def test_the_prompt_says_a_caption_style_request_stays_a_style_edit_with_no_caption() -> None:
    """Live 2026-10-20 (sessions/hard_04.yaml): with no caption in the context, Groq read "Make
    it bigger" as not_an_edit. Saying there is no caption is our code's job (NOTHING_TO_TARGET)."""
    rule = _rule("caption")
    assert "style_caption" in rule and "caption_ref" in rule
    assert "no caption" in rule and "not_an_edit" in rule


def test_the_prompt_says_auto_caption_has_no_target_and_differs_from_a_caption() -> None:
    """ADR-0016: phrasings the router does not know still reach auto_caption, and a caption the
    user writes themselves is never turned into captions for the whole video."""
    rule = _rule("auto_caption")
    assert "Target null" in rule and "text null" in rule
    assert "never auto_caption" in rule


def test_the_prompt_says_everything_is_the_whole_video_never_vague() -> None:
    """Live 2026-10-20 (sessions/hard_06.yaml): "Cut everything" came back as target vague,
    so it asked which part instead of refusing with WOULD_REMOVE_EVERYTHING."""
    rule = _rule("vague")
    assert "everything" in rule and "whole_video" in rule and "never vague" in rule


def test_the_prompt_says_adding_music_never_targets_music_ref() -> None:
    """Live 2026-10-20 (sessions/hard_04.yaml): "Add background music" came back with target
    music_ref "the music", which only names music that is already there."""
    rule = _rule("music")
    assert "target null" in rule and "never music_ref" in rule


def test_the_prompt_says_how_speakers_and_roles_are_read() -> None:
    """7.6 (A4): "the guest" stays the word guest (our code knows who that is), "everything X
    says about Y" is scope all, and naming roles is assign_role, never a cut."""
    speaker = _rule("topic speaker")
    assert "host" in speaker and "guest" in speaker and "speaker_2" in speaker
    assert "scope" in speaker and "all" in speaker
    roles = _rule("assign_role")
    assert "role_speaker" in roles and "speaker_1" in roles
