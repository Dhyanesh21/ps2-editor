"""LLM adapters (M4): instruction + context -> ParseResult (Intents only).

The LLM never sees an Operation and never converts a time: time phrases come back as the user's
own words and timeexpr reads them later. The provider is chosen in .env alone (ADR-0015): any
service with the OpenAI chat-completions API and strict structured outputs (Groq by default), called
with stdlib urllib like app/media/stt.py (no client library, see SOURCES.md).

    OpenAICompatClient  one strict-JSON chat call to LLM_BASE_URL (GroqClient is the same class)
    GroqParser          a real model, one retry on bad output, one backoff on HTTP 429
    MockParser          replays tests/fixtures/parses/*.json, no key
    CachedParser        either one, behind the parse cache
A provider with another API is one more ChatClient class; nothing else changes.
"""

import json
import logging
import re
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel, ValidationError

from app.engine.models import ParseContext, ParseResult
from app.engine.validator import LanguageError
from app.parser.cache import ParseCache, cache_key
from app.parser.config import GROQ_URL, PROVIDERS, LlmSettings

log = logging.getLogger(__name__)

PostFn = Callable[[str, dict[str, str], bytes, int], tuple[int, bytes]]
SleepFn = Callable[[float], None]


class ChatClient(Protocol):
    """What the parser and the decider need from a provider: one strict-JSON chat answer."""

    def chat_json(
        self, *, model: str, system: str, user: str, name: str, schema: dict[str, Any]
    ) -> Any: ...


USER_AGENT = "incubrix-ps2/0.1"

SYSTEM_PROMPT = """\
You turn one instruction about editing a talking-head video into Intents. You only describe what
the user MEANT. You never compute times and you never decide where a cut goes.

Rules:
- Copy every time phrase exactly as the user wrote it into time_text ("the first 30 seconds",
  "from 1:00 to 1:30", "at 5:00 in the original"). Never convert, shorten or calculate it.
- One Intent per part of a multi-part instruction, in the order the user said them (at most 5).
- op is one of the allowed values. If the text is not a video edit, use not_an_edit and say why.
- target: time (a time phrase), words (spoken words the user quotes), topic (a subject such as
  "pricing"), caption_ref ("that caption", "it" for a caption), edit_ref (a past edit),
  music_ref ("the music"), whole_video, or vague (you cannot tell what part is meant).
- speed: factor is the number the user said (2 for 2x, 0.5 for half speed). factor_mode is
  "absolute" for "at 3x" and "relative" for "3x faster" or "twice as fast again". "Make it
  faster" / "speed it up more" with no number: factor_mode "relative", factor null, target null.
- topic speaker: whose lines the topic is about. "the guest" / "the host" = guest / host (copy
  the role word, never guess its speaker number), "speaker 2" = speaker_2, anyone = null. scope
  "all" for "everything / all / whatever the guest says about X", else null.
- assign_role: "speaker 1 is the host", "the guest is speaker 2": one Intent per speaker named,
  role_speaker speaker_1 and role host (or guest), target null. Never a cut.
- words: extent "after" for "everything after I say thanks", "before" for "everything before
  ...", otherwise null (only those words).
- vague: "the boring part", "make it shorter", "cut the bad bits": cut with target vague and
  the user's phrase as hint. Never invent a time or a topic for it. A part with a named subject
  ("the part about pricing") is topic, never vague. "Everything", "the whole video", "all of it"
  ("cut everything", "speed up everything") are whole_video, never vague.
- caption_ref also names a place: "cut that caption" is cut with target caption_ref.
- caption: text is exactly what the user typed. style_caption: size "bigger"/"smaller" for relative.
  "Make it bigger", "make it red", "move it to the top" are style_caption with caption_ref
  (hint "it") even when the context lists no caption: never not_an_edit (if there is no caption,
  our code tells the user).
- auto_caption: "auto-caption", "subtitle the video", "caption every line", "add captions to
  everything": captions made from the transcript for the whole video. Target null, text null.
  A caption with its own text or a place ("caption 'Hi' on welcome") is caption, never auto_caption.
- bleep / mute: target is usually the words to hide (words) or a time phrase.
- reorder: target is the part to move; after is where it goes: words ("after I say thanks"), a
  time phrase, or time_text "the start" / "the end". Leave after null for "to the start".
- music: background music under the whole video; music_source "generated" unless the user gives
  a file. Adding music ("add background music") has target null, never music_ref: music_ref
  names music that is already there. "the music" as a target is music_ref ("remove the music"
  is restore with music_ref).
- remove_fillers: "remove the ums", "cut the filler words": target null (the whole video).
- remove_silences: "shorten the pauses", "cut the dead air", "silences longer than 2 seconds":
  target null; min_silence_s is the length the user said in seconds (2), else null.
- protect_pause: "keep the pause after I say thanks": target is the words the pause comes after
  (words "thanks"), or a time phrase for "keep the pause at 1:20".
- restore: "put the intro back", "bring back the part I cut": the target is a past edit, so it is
  edit_ref with the user's own words as hint ("the intro", "what I removed"), never a time, even
  if an edit in the context names one. "put back what I removed" / "the part I cut" = edit_ref
  with group_type "cut".
- edit_ref fields: ordinal is the position the user said (1 "the first", 2 "the second", -1 "the
  last", -2 "the second-to-last" / "penultimate"), else null. group_type is the kind of edit they
  named ("the cut", "what I removed" = cut; "the speed change" = speed; "the caption" = caption),
  else null. "the second-to-last cut" = ordinal -2, group_type cut.
- undo with a named edit ("undo the second-to-last cut") is op undo with that edit_ref as target;
  a plain "undo" has target null.
- keep: for undo/redo/restore only, when the user says "but keep the music": keep is music_ref.
- Use null for every field that does not apply. The context lists the current captions and edits so
  you can tell what "that caption" or "the intro edit" refers to.
"""


class BadOutput(Exception):
    """The model answered, but not with usable JSON. Worth one more try; not an outage."""


def _transport(url: str, headers: dict[str, str], data: bytes, timeout_s: int) -> tuple[int, bytes]:
    request = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout_s) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:  # a 4xx/5xx is an answer, not an outage
        return error.code, error.read()


Usage = dict[str, dict[str, int]]  # model -> {"calls", "prompt_tokens", "completion_tokens"}


class UsageMeter:
    """What each model was billed for in one job, from the `usage` block of Groq's answers (I9).

    Every answer that reached the model counts, a refused or invalid one too (it is billed); a
    rate-limited 429 does not. A cached parse makes no call, so it adds nothing.
    """

    def __init__(self) -> None:
        self.by_model: Usage = {}

    def add(self, model: str, payload: bytes) -> None:
        try:
            usage = json.loads(payload).get("usage") or {}
        except (ValueError, AttributeError):
            usage = {}
        entry = self.by_model.setdefault(
            model, {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0}
        )
        entry["calls"] += 1
        for field in ("prompt_tokens", "completion_tokens"):
            value = usage.get(field) if isinstance(usage, dict) else None
            entry[field] += value if isinstance(value, int) else 0


def add_usage(total: Usage, more: Usage) -> Usage:
    """Two usage records added up, model by model."""
    out = {model: dict(counts) for model, counts in total.items()}
    for model, counts in more.items():
        entry = out.setdefault(model, {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0})
        for field, value in counts.items():
            entry[field] = entry.get(field, 0) + value
    return out


class OpenAICompatClient:
    """One strict-JSON chat call to an OpenAI-compatible API. Shared by the parser and the LLM
    decider. Groq's own error bodies are read where they appear; other providers never match."""

    def __init__(
        self,
        api_key: str,
        *,
        post: PostFn | None = None,
        sleep: SleepFn | None = None,
        timeout_s: int = 30,
        backoff_s: float = 1.0,
        base_url: str = GROQ_URL,
        provider: str = "groq",
        meter: UsageMeter | None = None,
    ) -> None:
        if not api_key.strip():
            raise LanguageError(
                "PROVIDER_UNAVAILABLE",
                f"No API key is configured for the language model ({provider}): set LLM_API_KEY",
            )
        if not base_url.startswith(("http://", "https://")):
            raise ValueError("base_url must be an http(s) URL")
        self._key = api_key
        self._post = post or _transport
        self._sleep = sleep or time.sleep
        self._timeout_s = timeout_s
        self._backoff_s = backoff_s
        self._url = base_url
        self.provider = provider
        self._meter = meter

    def __repr__(self) -> str:  # never show the key
        return f"OpenAICompatClient(provider={self.provider!r})"

    def chat_json(
        self, *, model: str, system: str, user: str, name: str, schema: dict[str, Any]
    ) -> Any:
        """The model's JSON answer. Raises BadOutput, or LanguageError(PROVIDER_UNAVAILABLE)."""
        body = json.dumps(
            {
                "model": model,
                "temperature": 0,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {"name": name, "strict": True, "schema": schema},
                },
            }
        ).encode("utf-8")
        status, payload = self._send(body)
        if status == 429:  # rate limited: one short wait, one more try, then give up
            self._sleep(self._backoff_s)
            status, payload = self._send(body)
        if self._meter is not None and status in (200, 400):  # it reached the model: billed
            self._meter.add(model, payload)
        return self._content(status, payload)

    def _send(self, body: bytes) -> tuple[int, bytes]:
        headers = {
            "Authorization": f"Bearer {self._key}",
            "Content-Type": "application/json",
            # Groq's front door blocks Python's default agent with "403 error code: 1010"
            "User-Agent": USER_AGENT,
        }
        try:
            return self._post(self._url, headers, body, self._timeout_s)
        except OSError:  # includes timeouts and refused connections
            raise LanguageError(
                "PROVIDER_UNAVAILABLE", "The language model service could not be reached"
            ) from None

    @staticmethod
    def _content(status: int, payload: bytes) -> Any:
        if status == 400 and b"json_validate_failed" in payload:
            raise BadOutput("the model's answer failed Groq's own schema check")
        if status in (401, 403):
            raise LanguageError(
                "PROVIDER_UNAVAILABLE", "The language model service rejected the API key"
            )
        if status == 400:  # the provider refused the request itself: sending it again cannot help
            details, said = _refusal(payload)
            log.warning("The language model refused the request (HTTP 400; %s): %s", details, said)
            raise LanguageError(
                "LLM_REQUEST_REJECTED",
                f"The language model service refused our request as invalid (HTTP 400; "
                f"{details}). This is a problem on our side, not an outage: nothing was "
                "changed, and sending it again will not help.",
            )
        if status != 200:
            raise LanguageError(
                "PROVIDER_UNAVAILABLE",
                "The language model service is busy, down or refused the request. Try again later.",
            )
        try:
            content = json.loads(payload)["choices"][0]["message"]["content"]
            return json.loads(content)
        except (ValueError, KeyError, IndexError, TypeError):
            raise BadOutput("the model's answer was not JSON") from None


GroqClient = OpenAICompatClient  # the name before ADR-0015: Groq is one OpenAI-compatible provider


def chat_client(
    settings: LlmSettings,
    *,
    post: PostFn | None = None,
    sleep: SleepFn | None = None,
    meter: UsageMeter | None = None,
) -> OpenAICompatClient:
    """The ONE place a real provider is built, for the parser and the decider alike (ADR-0015)."""
    provider = settings.provider()
    if provider not in PROVIDERS or provider == "mock":
        raise ValueError(
            f"LLM_PROVIDER must be one of {', '.join(PROVIDERS)}, not {settings.llm_provider!r}"
        )
    base_url = settings.base_url()
    if not base_url:
        raise ValueError(f"LLM_PROVIDER={provider} needs LLM_BASE_URL (its chat-completions URL)")
    return OpenAICompatClient(
        settings.api_key(),
        post=post,
        sleep=sleep,
        timeout_s=settings.llm_timeout_s,
        backoff_s=settings.llm_backoff_s,
        base_url=base_url,
        provider=provider,
        meter=meter,
    )


# Groq's error fields that are machine values, quoted in the answer when they look like one.
# Its `message` is free text that can echo the request, so it only goes to the log.
_FIELDS = (
    ("type", re.compile(r"^[a-z0-9_]{1,64}$")),
    ("code", re.compile(r"^[a-z0-9_]{1,64}$")),
    ("schema_code", re.compile(r"^[a-z0-9_]{1,64}$")),
    ("param", re.compile(r"^[A-Za-z0-9_.\[\]]{1,64}$")),
    ("schema_path", re.compile(r"^[A-Za-z0-9_/$.\-]{1,200}$")),
)
_LOGGED_CHARS = 300


def _refusal(payload: bytes) -> tuple[str, str]:
    """A 400's details as ('type invalid_request_error, param response_format, ...', free text).
    Not every 400 is a schema problem, so nothing here guesses: it repeats what Groq said."""
    try:
        error = json.loads(payload).get("error")
    except (ValueError, AttributeError):
        error = None
    if not isinstance(error, dict):
        return "no details given", payload[:_LOGGED_CHARS].decode("utf-8", "replace")
    shown = [
        f"{name} {value}"
        for name, pattern in _FIELDS
        if isinstance(value := error.get(name), str) and pattern.match(value)
    ]
    said = error.get("message")
    return ", ".join(shown) or "no details given", str(said or "")[:_LOGGED_CHARS]


# ---------------- schema ----------------
_DROPPED = {"default", "title", "minItems", "maxItems", "format", "pattern", "discriminator"}


def _fix(node: Any) -> Any:
    """Rewrite one schema node for Groq strict mode. See strict_schema."""
    if not isinstance(node, dict):
        return node
    out: dict[str, Any] = {}
    for key, value in node.items():
        if key in _DROPPED:
            continue
        if key == "const":
            out["enum"] = [value]
        elif key in ("properties", "$defs"):  # names here are data, not keywords
            out[key] = {name: _fix(sub) for name, sub in value.items()}
        elif key in ("oneOf", "anyOf"):
            out["anyOf"] = out.get("anyOf", []) + [_fix(sub) for sub in value]
        elif key == "items":
            out[key] = _fix(value)
        else:
            out[key] = value
    if "anyOf" in out:  # a union inside a union (X | None around a tagged union) becomes flat
        flat: list[Any] = []
        for branch in out["anyOf"]:
            flat.extend(branch["anyOf"] if set(branch) == {"anyOf"} else [branch])
        out["anyOf"] = flat
    if "properties" in out:
        out["required"] = list(out["properties"])
        out["additionalProperties"] = False
    return out


def strict_schema(model: type[BaseModel]) -> dict[str, Any]:
    """The JSON Schema of `model` in the shape Groq's strict:true accepts.

    Rules (console.groq.com/docs/structured-outputs): every property required, every object
    closed with additionalProperties false, an optional value is a union with null, unions are
    anyOf. Keywords the docs do not list as supported (oneOf, discriminator, minItems, maxItems,
    default, format, pattern) are removed or rewritten; Pydantic re-checks the answer anyway.
    """
    fixed: dict[str, Any] = _fix(model.model_json_schema())
    return fixed


# ---------------- parsers ----------------
class Parser:
    """What the pipeline calls. Raises LanguageError (PARSE_FAILED / PROVIDER_UNAVAILABLE /
    LLM_REQUEST_REJECTED)."""

    def parse(self, instruction: str, context: ParseContext) -> ParseResult:
        raise NotImplementedError


def _user_message(instruction: str, context: ParseContext) -> str:
    shown = json.dumps(context.model_dump(mode="json"), ensure_ascii=False, sort_keys=True)
    return f"Context (JSON):\n{shown}\n\nInstruction:\n{instruction}"


class GroqParser(Parser):
    def __init__(self, client: ChatClient, *, model: str, fallback_model: str) -> None:
        self._client = client
        self.model = model
        self.fallback_model = fallback_model or model
        self._schema = strict_schema(ParseResult)

    def __repr__(self) -> str:
        return f"GroqParser(model={self.model!r})"

    def parse(self, instruction: str, context: ParseContext) -> ParseResult:
        user = _user_message(instruction, context)
        for model in (self.model, self.fallback_model):  # bad output earns ONE retry
            try:
                raw = self._client.chat_json(
                    model=model,
                    system=SYSTEM_PROMPT,
                    user=user,
                    name="parse_result",
                    schema=self._schema,
                )
                return ParseResult.model_validate(raw)
            except (BadOutput, ValidationError):
                continue
        raise LanguageError(
            "PARSE_FAILED", "The language model did not return a usable reading of that instruction"
        )


def _normalise(text: str) -> str:
    return " ".join(text.lower().strip().rstrip(".!?").split())


class MockParser(Parser):
    """Replays saved parses. Each file is {"instruction": "...", "result": <ParseResult>}."""

    def __init__(self, folder: Path) -> None:
        self._saved: dict[str, ParseResult] = {}
        for path in sorted(folder.glob("*.json")):
            try:
                doc = json.loads(path.read_text())
                result = ParseResult.model_validate(doc["result"])
                key = _normalise(doc["instruction"])
            except (ValueError, KeyError, TypeError) as error:
                raise ValueError(f"{path.name} is not a valid saved parse: {error}") from error
            if key in self._saved:
                raise ValueError(f"{path.name}: instruction {key!r} is saved twice")
            self._saved[key] = result

    def parse(self, instruction: str, context: ParseContext) -> ParseResult:
        found = self._saved.get(_normalise(instruction))
        if found is None:
            raise LanguageError("PARSE_FAILED", "The mock has no saved reading of that instruction")
        return found


class CachedParser(Parser):
    def __init__(self, inner: Parser, cache: ParseCache) -> None:
        self._inner = inner
        self._cache = cache

    def parse(self, instruction: str, context: ParseContext) -> ParseResult:
        key = cache_key(instruction, context)
        saved = self._cache.get(key)
        if saved is not None:
            try:
                return ParseResult.model_validate(saved)
            except ValidationError:
                pass  # the schema moved on since it was saved: ask again
        result = self._inner.parse(instruction, context)  # a failure raises and is not cached
        self._cache.set(key, result.model_dump(mode="json"))
        return result


def get_parser(
    settings: LlmSettings,
    *,
    cache: ParseCache | None = None,
    post: PostFn | None = None,
    sleep: SleepFn | None = None,
    meter: UsageMeter | None = None,
) -> Parser:
    parser: Parser
    if settings.provider() == "mock":
        parser = MockParser(Path(settings.llm_mock_dir))
    else:
        client = chat_client(settings, post=post, sleep=sleep, meter=meter)
        parser = GroqParser(
            client, model=settings.llm_model, fallback_model=settings.llm_fallback_model
        )
    return CachedParser(parser, cache) if cache is not None else parser
