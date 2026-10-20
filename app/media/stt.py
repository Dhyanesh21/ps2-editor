"""Speech to text behind one interface.

`map_deepgram` is the only code that knows Deepgram's JSON. It produces the canonical
`Transcript` (app/media/transcript.py); a future provider adapter does the same and nothing
downstream changes. Providers return words only: sentences are derived later, by our own code
(app/media/sentences.py), and are never taken from a provider.

Times: seconds become whole milliseconds exactly (decimal text, never floats), half up, once.
Error messages are fixed templates: raw provider output could echo secrets.
"""

import json
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import replace
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Protocol

from app.media.config import DEEPGRAM_URL, MediaSettings
from app.media.errors import MediaError
from app.media.probe import seconds_to_ms
from app.media.transcript import SttSource, Transcript, Word, word_id

CLAMP_WARNING = "WORD_TIMING_CLAMPED"
PostFn = Callable[[str, dict[str, str], bytes, int], tuple[int, bytes]]


class SttProvider(Protocol):
    def transcribe(self, wav_path: Path) -> Transcript: ...


def _bad(why: str = "The speech-to-text answer was not in the expected format") -> MediaError:
    return MediaError("STT_BAD_RESPONSE", why, False)


def _number(value: Any) -> Decimal:
    """A JSON number as an exact decimal. Booleans, strings and non-finite values are refused."""
    if isinstance(value, bool) or not isinstance(value, int | float | Decimal):
        raise _bad()
    try:
        number = Decimal(str(value))  # str(float) is the shortest text that round-trips
    except InvalidOperation:
        raise _bad() from None
    if not number.is_finite():
        raise _bad()
    return number


def _ms(value: Any) -> int:
    seconds = _number(value)
    if seconds < 0:
        raise _bad()
    return seconds_to_ms(str(seconds))


def _speaker(entry: dict[str, Any]) -> str | None:
    value = entry.get("speaker")
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise _bad()
    return f"speaker_{value + 1}"  # Deepgram counts from 0


def _raw_words(response: Any) -> list[Any]:
    try:
        words = response["results"]["channels"][0]["alternatives"][0]["words"]
    except (KeyError, IndexError, TypeError):
        raise _bad() from None
    if not isinstance(words, list):
        raise _bad()
    return words


def map_deepgram(response: Any) -> Transcript:
    """Deepgram pre-recorded JSON -> canonical transcript.

    Text is `punctuated_word` (the sentence rules need its punctuation), falling back to `word`.
    Only the words are read: any paragraphs, sentences or utterances section is ignored.
    If a word's end runs into the next word (seen on nova-3), the end is trimmed to the next
    word's start and the transcript carries a WORD_TIMING_CLAMPED warning. When the two words
    have different speakers, the overlap is also kept in `overlaps` (O1d): after the trim it
    would look like two words that merely touch.
    """
    raw = _raw_words(response)
    if not raw:
        raise MediaError(
            "NO_SPEECH_DETECTED",
            "No speech was found in the audio. Check that the recording has a voice in it.",
            False,
        )

    parsed: list[tuple[str, int, int, float, str | None]] = []
    for entry in raw:
        if not isinstance(entry, dict) or not isinstance(entry.get("word"), str):
            raise _bad()
        punctuated = entry.get("punctuated_word")
        text = punctuated if isinstance(punctuated, str) and punctuated.strip() else entry["word"]
        start, end = _ms(entry.get("start")), _ms(entry.get("end"))
        if end < start:
            raise _bad()
        parsed.append((text, start, end, float(_number(entry.get("confidence"))), _speaker(entry)))

    clamped = False
    words: list[Word] = []
    overlaps: list[tuple[str, str, int]] = []
    for index, (text, start, end, confidence, speaker) in enumerate(parsed):
        if index + 1 < len(parsed):
            next_start, next_speaker = parsed[index + 1][1], parsed[index + 1][4]
            if next_start < start:
                raise _bad()  # we never reorder a provider's words
            if end > next_start:
                if speaker is not None and next_speaker is not None and speaker != next_speaker:
                    overlaps.append((word_id(index + 1), word_id(index + 2), end - next_start))
                end, clamped = next_start, True
        words.append(Word(word_id(index + 1), text, start, end, confidence, speaker))
    warnings = (CLAMP_WARNING,) if clamped else ()
    return Transcript(
        tuple(words),
        warnings=warnings,
        source=_deepgram_source(response),
        overlaps=tuple(overlaps),
    )


def _deepgram_source(response: Any) -> SttSource | None:
    """The model Deepgram says it used: metadata.model_info, e.g. nova-2 '2-general-nova
    2024-01-06.5664'. None when the answer does not say."""
    metadata = response.get("metadata") if isinstance(response, dict) else None
    info = metadata.get("model_info") if isinstance(metadata, dict) else None
    if not isinstance(info, dict) or not info:
        return None
    first = next(iter(info.values()))
    if not isinstance(first, dict):
        return None
    name, version = str(first.get("name", "")), str(first.get("version", ""))
    model = str(first.get("arch") or name or "unknown")
    return SttSource("deepgram", model, " ".join(p for p in (name, version) if p) or "unknown")


def _parse_json(raw: bytes) -> Any:
    try:
        return json.loads(raw, parse_float=Decimal)  # keep the exact decimal text of each time
    except ValueError:
        raise _bad("The speech-to-text answer was not valid JSON") from None


class MockSTT:
    """Returns one saved Deepgram answer for any audio, so tests and demos need no key."""

    def __init__(self, fixture: Path) -> None:
        self._fixture = fixture

    def transcribe(self, wav_path: Path) -> Transcript:
        try:
            raw = self._fixture.read_bytes()
        except OSError:
            raise _bad("The mock transcript file could not be read") from None
        transcript = map_deepgram(_parse_json(raw))  # the fixture's own metadata is not ours
        return replace(transcript, source=SttSource("mock", self._fixture.name, "fixture"))


def _urllib_post(
    url: str, headers: dict[str, str], data: bytes, timeout_s: int
) -> tuple[int, bytes]:
    request = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout_s) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:  # a 4xx/5xx is an answer, not an outage
        return error.code, error.read()


class DeepgramSTT:
    def __init__(
        self,
        api_key: str,
        model: str,
        *,
        post: PostFn | None = None,
        timeout_s: int = 600,
        base_url: str = DEEPGRAM_URL,
        mip_opt_out: bool = True,
    ) -> None:
        if not api_key.strip():
            raise MediaError("STT_AUTH_FAILED", "No Deepgram API key is configured", False)
        if urllib.parse.urlparse(base_url).scheme not in ("http", "https"):
            raise ValueError("base_url must be an http(s) URL")
        self.model = model
        self._key = api_key
        self._post = post or _urllib_post
        self._timeout_s = timeout_s
        self._url = base_url
        self._mip_opt_out = mip_opt_out

    def __repr__(self) -> str:  # never show the key
        return f"DeepgramSTT(model={self.model!r})"

    def transcribe(self, wav_path: Path) -> Transcript:
        try:
            audio = wav_path.read_bytes()
        except OSError:
            raise MediaError(
                "UNREADABLE_MEDIA", "The audio file could not be read", False
            ) from None
        params = [
            ("model", self.model),
            ("filler_words", "true"),
            ("diarize", "true"),
            ("smart_format", "false"),
            ("punctuate", "true"),
        ]
        if self._mip_opt_out:  # Deepgram's "Model Improvement Program": do not train on our audio
            params.append(("mip_opt_out", "true"))
        query = urllib.parse.urlencode(params)
        headers = {"Authorization": f"Token {self._key}", "Content-Type": "audio/wav"}
        try:
            status, payload = self._post(f"{self._url}?{query}", headers, audio, self._timeout_s)
        except OSError:  # includes timeouts and refused connections
            raise MediaError(
                "STT_PROVIDER_UNAVAILABLE", "The speech-to-text service could not be reached", True
            ) from None
        if status in (401, 403):
            raise MediaError(
                "STT_AUTH_FAILED", "The speech-to-text service rejected the API key", False
            )
        if status in (408, 429) or status >= 500:
            raise MediaError(
                "STT_PROVIDER_UNAVAILABLE",
                "The speech-to-text service is busy or down. Try again later.",
                True,
            )
        if status != 200:
            raise _bad("The speech-to-text service rejected the request")
        return map_deepgram(_parse_json(payload))


def get_stt(settings: MediaSettings) -> SttProvider:
    key = settings.deepgram_api_key.get_secret_value()
    provider = settings.stt_provider.strip().lower() or ("deepgram" if key else "mock")
    if provider == "mock":
        return MockSTT(Path(settings.stt_mock_fixture))
    if provider == "deepgram":
        return DeepgramSTT(
            key,
            settings.stt_model,
            timeout_s=settings.stt_timeout_s,
            base_url=settings.stt_base_url.strip() or DEEPGRAM_URL,
            mip_opt_out=settings.deepgram_mip_opt_out,
        )
    raise ValueError(f"unknown STT_PROVIDER {provider!r}; use 'mock' or 'deepgram'")
