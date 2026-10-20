import itertools
import json
import socket
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest

from app.media.config import MediaSettings
from app.media.errors import MediaError
from app.media.sentences import SentenceRules, segment_sentences, sentence_text
from app.media.stt import DeepgramSTT, MockSTT, get_stt, map_deepgram
from app.media.transcript import SttSource, Transcript

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
SECRET = "KEY-abc123-secret"


def load(name: str) -> dict[str, Any]:
    with open(FIXTURES / name) as f:
        data: dict[str, Any] = json.load(f, parse_float=Decimal)
    return data


def body(*words: dict[str, Any]) -> dict[str, Any]:
    return {"results": {"channels": [{"alternatives": [{"words": list(words)}]}]}}


def dg(
    word: str,
    start: Any,
    end: Any,
    *,
    punct: str | None = None,
    conf: Any = 0.9,
    speaker: Any = 0,
) -> dict[str, Any]:
    entry: dict[str, Any] = {"word": word, "start": start, "end": end, "confidence": conf}
    if punct is not None:
        entry["punctuated_word"] = punct
    if speaker is not ...:
        entry["speaker"] = speaker
    return entry


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    # The container's environment comes from .env and may hold a real key: never let it in.
    for name in (
        "STT_PROVIDER", "STT_MODEL", "DEEPGRAM_API_KEY", "STT_MOCK_FIXTURE", "STT_TIMEOUT_S",
        "SENTENCE_MAX_WORDS", "SENTENCE_MAX_MS", "SENTENCE_MIN_WORDS",
    ):  # fmt: skip
        monkeypatch.delenv(name, raising=False)


# --- the mapper, pinned to real Deepgram answers --------------------------------------------


def test_five_words_of_the_real_nova_3_capture() -> None:
    transcript = map_deepgram(load("deepgram_nova3_sample.json"))
    # position -> (text, start_ms, end_ms, confidence, speaker); the table the user approved
    pinned = {
        1: ("Hi.", 5760, 6400, 0.72021484, "speaker_1"),
        5: ("test", 7680, 7920, 0.62939453, "speaker_1"),
        9: ("Today,", 11520, 12000, 0.8059082, "speaker_1"),
        16: ("Raising", 14896, 15376, 0.9338379, "speaker_1"),
        27: ("boy.", 23376, 23536, 0.97875977, "speaker_1"),
    }
    for position, (text, start, end, conf, speaker) in pinned.items():
        word = transcript.words[position - 1]
        assert (word.id, word.text) == (f"w_{position:04d}", text)
        assert (word.start_ms, word.end_ms, word.confidence, word.speaker) == (
            start,
            end,
            conf,
            speaker,
        )


def test_a_filler_in_the_real_nova_2_capture_is_an_ordinary_word() -> None:
    transcript = map_deepgram(load("deepgram_sample.json"))

    first, second, filler = transcript.words[0], transcript.words[1], transcript.words[16]

    assert (first.id, first.text, first.start_ms, first.end_ms) == ("w_0001", "Hi.", 5840, 6340)
    assert (second.text, second.start_ms, second.end_ms) == ("This", 6480, 6720)
    assert (filler.id, filler.text, filler.start_ms, filler.end_ms) == (
        "w_0017",
        "uh,",
        13120,
        13600,
    )
    assert filler.confidence == 0.9941406


@pytest.mark.parametrize(
    ("name", "words", "fillers"),
    [
        ("deepgram_sample.json", 31, 1),
        ("deepgram_long.json", 509, 9),
        ("deepgram_third.json", 273, 8),
        ("deepgram_nova3_sample.json", 27, 0),
        ("deepgram_nova3_long.json", 499, 0),
        ("deepgram_nova3_third.json", 264, 0),
    ],
)
def test_real_captures_map_and_keep_their_fillers(name: str, words: int, fillers: int) -> None:
    transcript = map_deepgram(load(name))

    found = [w for w in transcript.words if w.text.lower().strip(",.?!") in {"um", "uh"}]
    assert len(transcript.words) == words
    assert len(found) == fillers  # nova-3 returned none: the evidence behind ADR-0002
    assert all(w.text.strip() for w in transcript.words)
    assert {w.speaker for w in transcript.words} == {"speaker_1"}


@pytest.mark.parametrize(
    ("name", "clamped"),
    [
        ("deepgram_nova3_long.json", {14: 14345, 135: 57200}),
        ("deepgram_nova3_third.json", {82: 42785, 239: 118020}),
    ],
)
def test_real_overlaps_are_trimmed_to_the_next_words_start(
    name: str, clamped: dict[int, int]
) -> None:
    transcript = map_deepgram(load(name))

    for position, end_ms in clamped.items():
        word = transcript.words[position - 1]
        assert word.end_ms == end_ms == transcript.words[position].start_ms
    assert transcript.warnings == ("WORD_TIMING_CLAMPED",)


@pytest.mark.parametrize(
    "name", ["deepgram_sample.json", "deepgram_long.json", "deepgram_third.json"]
)
def test_clean_captures_need_no_clamping(name: str) -> None:
    assert map_deepgram(load(name)).warnings == ()


# --- the mapper's rules, on small inline answers --------------------------------------------


def test_seconds_become_whole_milliseconds_exactly_and_half_up() -> None:
    transcript = map_deepgram(
        body(
            dg("a", Decimal("1.0005"), Decimal("1.0015")),
            dg("b", Decimal("5.7599998"), Decimal("5.9")),
            dg("c", Decimal(6), Decimal("6.0004")),
        )
    )

    assert [(w.start_ms, w.end_ms) for w in transcript.words] == [
        (1001, 1002),
        (5760, 5900),
        (6000, 6000),
    ]


def test_floats_int_and_decimals_give_the_same_milliseconds() -> None:
    as_float = map_deepgram(body(dg("a", 5.7599998, 6.4)))
    as_decimal = map_deepgram(body(dg("a", Decimal("5.7599998"), Decimal("6.4"))))
    as_int = map_deepgram(body(dg("a", 5, 6)))

    assert as_float == as_decimal
    assert (as_int.words[0].start_ms, as_int.words[0].end_ms) == (5000, 6000)


def test_ids_come_from_position_only_and_repeat_exactly() -> None:
    answer = body(dg("a", 0, 1), dg("b", 1, 2), dg("c", 2, 3))

    first, second = map_deepgram(answer), map_deepgram(answer)

    assert [w.id for w in first.words] == ["w_0001", "w_0002", "w_0003"]
    assert first == second
    assert first.sha256() == second.sha256()


def test_ten_thousand_and_one_words_get_valid_ids() -> None:
    words = [dg("w", Decimal(i) / 100, Decimal(i) / 100 + Decimal("0.005")) for i in range(10001)]

    transcript = map_deepgram(body(*words))

    assert transcript.words[-1].id == "w_10001"


def test_text_is_the_punctuated_word_with_the_raw_word_as_fallback() -> None:
    transcript = map_deepgram(
        body(
            dg("hi", 0, 1, punct="Hi."),
            dg("there", 1, 2),
            dg("you", 2, 3, punct=""),
        )
    )

    assert [w.text for w in transcript.words] == ["Hi.", "there", "you"]


def test_speakers_are_numbered_from_one_and_may_be_unknown() -> None:
    transcript = map_deepgram(
        body(dg("a", 0, 1, speaker=0), dg("b", 1, 2, speaker=1), dg("c", 2, 3, speaker=...))
    )

    assert [w.speaker for w in transcript.words] == ["speaker_1", "speaker_2", None]


def test_an_overlap_is_trimmed_and_reported_once() -> None:
    transcript = map_deepgram(
        body(
            dg("about", Decimal("13.84"), Decimal("15.84")),
            dg("building", Decimal("14.345"), Decimal("15.225")),
            dg("x", Decimal("15.3"), Decimal("15.4")),
        )
    )

    assert [(w.start_ms, w.end_ms) for w in transcript.words] == [
        (13840, 14345),
        (14345, 15225),
        (15300, 15400),
    ]
    assert transcript.warnings == ("WORD_TIMING_CLAMPED",)


def test_a_word_trimmed_to_nothing_is_kept_with_zero_length() -> None:
    transcript = map_deepgram(body(dg("a", 1.0, 2.0), dg("b", 1.0, 1.5)))

    assert (transcript.words[0].start_ms, transcript.words[0].end_ms) == (1000, 1000)
    assert len(transcript.words) == 2


def test_other_sections_of_the_answer_are_ignored_even_if_malformed() -> None:
    plain = body(dg("a", 0, 1, punct="A."), dg("b", 1, 2))
    noisy = body(dg("a", 0, 1, punct="A."), dg("b", 1, 2))
    alternative = noisy["results"]["channels"][0]["alternatives"][0]
    alternative.update(paragraphs=5, sentences="nope", transcript=None, utterances=[1, 2])
    noisy["metadata"] = "garbage"
    noisy["results"]["utterances"] = {"x": 1}

    assert map_deepgram(noisy) == map_deepgram(plain)


def test_no_words_means_no_speech() -> None:
    with pytest.raises(MediaError) as caught:
        map_deepgram(body())

    assert caught.value.code == "NO_SPEECH_DETECTED"
    assert caught.value.retryable is False
    assert caught.value.message


@pytest.mark.parametrize(
    "answer",
    [
        [],
        {},
        {"results": {}},
        {"results": {"channels": []}},
        {"results": {"channels": [{}]}},
        {"results": {"channels": [{"alternatives": []}]}},
        {"results": {"channels": [{"alternatives": [{"words": "no"}]}]}},
        {"results": {"channels": [{"alternatives": [{"words": ["no"]}]}]}},
        body({"start": 0, "end": 1, "confidence": 0.9}),  # no word
        body({"word": "a", "end": 1, "confidence": 0.9}),  # no start
        body({"word": "a", "start": 0, "confidence": 0.9}),  # no end
        body({"word": "a", "start": 0, "end": 1}),  # no confidence
        body(dg("a", "abc", 1)),
        body(dg("a", "1.5", 2)),  # numbers must be numbers
        body(dg("a", True, 2)),
        body(dg("a", -1, 1)),
        body(dg("a", 2, 1)),  # ends before it starts
        body(dg("a", 2, 3), dg("b", 1, 1.5)),  # starts go backwards: we never reorder
        body(dg("a", 0, 1, speaker="x")),
        body(dg("a", 0, 1, speaker=True)),
        body(dg("a", 0, 1, speaker=-1)),
        body(dg(1, 0, 1)),  # type: ignore[arg-type]
    ],
)
def test_malformed_answers_are_a_bad_response_not_a_crash(answer: Any) -> None:
    with pytest.raises(MediaError) as caught:
        map_deepgram(answer)

    assert caught.value.code == "STT_BAD_RESPONSE"
    assert caught.value.retryable is False


# --- sentences on real transcripts ----------------------------------------------------------


def test_nova_3_short_clip_has_the_six_sentences_worked_out_by_hand() -> None:
    transcript = map_deepgram(load("deepgram_nova3_sample.json"))

    index = segment_sentences(transcript.words)

    assert [(s.first_word, s.last_word) for s in index.sentences] == [
        ("w_0001", "w_0001"),
        ("w_0002", "w_0006"),
        ("w_0007", "w_0008"),
        ("w_0009", "w_0015"),
        ("w_0016", "w_0017"),
        ("w_0018", "w_0027"),
    ]
    assert (
        sentence_text(transcript, index.sentences[3])
        == "Today, we'll talk about raising very briefly."
    )
    assert sentence_text(transcript, index.sentences[5]) == (
        "That step one, step two, step three, that's it, boy."
    )


@pytest.mark.parametrize(
    "name",
    [
        "deepgram_sample.json", "deepgram_long.json", "deepgram_third.json",
        "deepgram_nova3_sample.json", "deepgram_nova3_long.json", "deepgram_nova3_third.json",
    ],
)  # fmt: skip
def test_every_real_capture_segments_within_the_default_bounds(name: str) -> None:
    transcript = map_deepgram(load(name))
    rules = SentenceRules()

    index = segment_sentences(transcript.words, rules)

    covered = sum(int(s.last_word[2:]) - int(s.first_word[2:]) + 1 for s in index.sentences)
    assert covered == len(transcript.words)
    assert all(
        int(s.last_word[2:]) - int(s.first_word[2:]) + 1 <= rules.max_words for s in index.sentences
    )
    assert all(s.end_ms - s.start_ms <= rules.max_ms for s in index.sentences)
    assert index.transcript_sha256 == transcript.sha256()


# --- a real multi-speaker meeting (AMI ES2002a, CC BY 4.0; 4 people, ~19 minutes) ------------

MEETING = "deepgram_ami_es2002a.json"


def raw_words(name: str) -> list[dict[str, Any]]:
    answer = load(name)
    return list(answer["results"]["channels"][0]["alternatives"][0]["words"])


def test_the_meeting_has_four_speakers_numbered_from_one_in_the_providers_order() -> None:
    transcript = map_deepgram(load(MEETING))
    raw = raw_words(MEETING)  # read straight from the answer, not through our mapper

    assert len(transcript.words) == len(raw) == 2453
    assert [w.speaker for w in transcript.words] == [f"speaker_{r['speaker'] + 1}" for r in raw]
    assert {w.speaker for w in transcript.words} == {f"speaker_{n}" for n in (1, 2, 3, 4)}
    assert transcript.warnings == ()


def test_a_speaker_change_always_starts_a_new_sentence_and_no_sentence_mixes_speakers() -> None:
    transcript = map_deepgram(load(MEETING))
    index = segment_sentences(transcript.words)

    sentence_of = {}
    for number, sentence in enumerate(index.sentences):
        first, last = int(sentence.first_word[2:]), int(sentence.last_word[2:])
        for position in range(first, last + 1):
            sentence_of[position] = number
        speakers = {transcript.words[p - 1].speaker for p in range(first, last + 1)}
        assert speakers == {sentence.speaker}

    changes = [
        position
        for position in range(1, len(transcript.words))
        if transcript.words[position - 1].speaker != transcript.words[position].speaker
    ]
    assert len(changes) == 134
    assert all(sentence_of[p] != sentence_of[p + 1] for p in changes)


def test_the_meeting_is_cut_into_contiguous_sentences_within_the_bounds() -> None:
    transcript = map_deepgram(load(MEETING))
    rules = SentenceRules()

    index = segment_sentences(transcript.words, rules)

    ranges = [(int(s.first_word[2:]), int(s.last_word[2:])) for s in index.sentences]
    assert ranges[0][0] == 1 and ranges[-1][1] == len(transcript.words)
    assert all(nxt[0] == prev[1] + 1 for prev, nxt in itertools.pairwise(ranges))
    assert all(last - first + 1 <= rules.max_words for first, last in ranges)
    assert all(s.end_ms - s.start_ms <= rules.max_ms for s in index.sentences)
    assert index.transcript_sha256 == transcript.sha256()


# --- MockSTT --------------------------------------------------------------------------------


def test_mock_returns_the_fixture_whatever_the_audio() -> None:
    mock = MockSTT(FIXTURES / "deepgram_sample.json")

    transcript = mock.transcribe(Path("/no/such/file.wav"))

    assert transcript == map_deepgram(load("deepgram_sample.json"))
    assert isinstance(transcript, Transcript)


def test_mock_with_a_missing_fixture_is_a_clear_error(tmp_path: Path) -> None:
    with pytest.raises(MediaError) as caught:
        MockSTT(tmp_path / "gone.json").transcribe(tmp_path / "a.wav")

    assert caught.value.code == "STT_BAD_RESPONSE"


# --- DeepgramSTT, with the network replaced by a recorder -----------------------------------


class FakePost:
    def __init__(self, status: int = 200, payload: bytes = b"", error: Exception | None = None):
        self.status, self.payload, self.error = status, payload, error
        self.calls: list[tuple[str, dict[str, str], bytes, int]] = []

    def __call__(
        self, url: str, headers: dict[str, str], data: bytes, timeout_s: int
    ) -> tuple[int, bytes]:
        self.calls.append((url, headers, data, timeout_s))
        if self.error:
            raise self.error
        return self.status, self.payload


@pytest.fixture
def wav(tmp_path: Path) -> Path:
    path = tmp_path / "speech.wav"
    path.write_bytes(b"RIFF....WAVEfake-audio")
    return path


def real_bytes(name: str = "deepgram_sample.json") -> bytes:
    return (FIXTURES / name).read_bytes()


def test_the_request_has_exactly_the_agreed_shape(wav: Path) -> None:
    post = FakePost(payload=real_bytes())

    transcript = DeepgramSTT(SECRET, "nova-2", post=post, timeout_s=77).transcribe(wav)

    url, headers, data, timeout_s = post.calls[0]
    parsed = urlparse(url)
    assert (parsed.scheme, parsed.netloc, parsed.path) == (
        "https",
        "api.deepgram.com",
        "/v1/listen",
    )
    assert parse_qs(parsed.query) == {
        "model": ["nova-2"],
        "filler_words": ["true"],
        "diarize": ["true"],
        "smart_format": ["false"],
        "punctuate": ["true"],
        "mip_opt_out": ["true"],
    }
    assert headers == {"Authorization": f"Token {SECRET}", "Content-Type": "audio/wav"}
    assert data == wav.read_bytes()
    assert timeout_s == 77
    assert transcript == MockSTT(FIXTURES / "deepgram_sample.json").transcribe(wav)


def test_the_training_opt_out_can_be_switched_off_on_purpose(wav: Path) -> None:
    post = FakePost(payload=real_bytes())

    DeepgramSTT(SECRET, "nova-2", post=post, mip_opt_out=False).transcribe(wav)

    assert "mip_opt_out" not in parse_qs(urlparse(post.calls[0][0]).query)


def test_the_model_is_whatever_was_configured(wav: Path) -> None:
    post = FakePost(payload=real_bytes("deepgram_nova3_sample.json"))

    DeepgramSTT(SECRET, "nova-3", post=post).transcribe(wav)

    assert parse_qs(urlparse(post.calls[0][0]).query)["model"] == ["nova-3"]


@pytest.mark.parametrize(
    ("status", "code", "retryable"),
    [
        (400, "STT_BAD_RESPONSE", False),
        (413, "STT_BAD_RESPONSE", False),
        (401, "STT_AUTH_FAILED", False),
        (403, "STT_AUTH_FAILED", False),
        (408, "STT_PROVIDER_UNAVAILABLE", True),
        (429, "STT_PROVIDER_UNAVAILABLE", True),
        (500, "STT_PROVIDER_UNAVAILABLE", True),
        (503, "STT_PROVIDER_UNAVAILABLE", True),
    ],
)
def test_http_failures_map_to_codes_and_never_echo_the_key(
    wav: Path, status: int, code: str, retryable: bool
) -> None:
    echo = json.dumps({"err_msg": f"bad token {SECRET}"}).encode()

    with pytest.raises(MediaError) as caught:
        DeepgramSTT(SECRET, "nova-2", post=FakePost(status, echo)).transcribe(wav)

    assert (caught.value.code, caught.value.retryable) == (code, retryable)
    assert SECRET not in str(caught.value)
    assert SECRET not in caught.value.message


@pytest.mark.parametrize("error", [TimeoutError(), ConnectionRefusedError(), OSError("down")])
def test_network_trouble_is_a_retryable_outage(wav: Path, error: Exception) -> None:
    with pytest.raises(MediaError) as caught:
        DeepgramSTT(SECRET, "nova-2", post=FakePost(error=error)).transcribe(wav)

    assert (caught.value.code, caught.value.retryable) == ("STT_PROVIDER_UNAVAILABLE", True)


def test_a_200_that_is_not_json_is_a_bad_response(wav: Path) -> None:
    with pytest.raises(MediaError) as caught:
        DeepgramSTT(SECRET, "nova-2", post=FakePost(200, b"<html>oops</html>")).transcribe(wav)

    assert caught.value.code == "STT_BAD_RESPONSE"


def test_a_200_with_no_words_is_no_speech(wav: Path) -> None:
    empty = json.dumps(body()).encode()

    with pytest.raises(MediaError) as caught:
        DeepgramSTT(SECRET, "nova-2", post=FakePost(200, empty)).transcribe(wav)

    assert caught.value.code == "NO_SPEECH_DETECTED"


def test_an_unreadable_audio_file_is_a_clear_error(tmp_path: Path) -> None:
    with pytest.raises(MediaError) as caught:
        DeepgramSTT(SECRET, "nova-2", post=FakePost()).transcribe(tmp_path / "missing.wav")

    assert caught.value.code == "UNREADABLE_MEDIA"


def test_the_key_is_not_in_the_repr_and_an_empty_key_is_refused() -> None:
    assert SECRET not in repr(DeepgramSTT(SECRET, "nova-2", post=FakePost()))
    with pytest.raises(MediaError) as caught:
        DeepgramSTT("", "nova-2")

    assert (caught.value.code, caught.value.retryable) == ("STT_AUTH_FAILED", False)


# --- the real HTTP transport, against a throwaway local server ------------------------------


@contextmanager
def serve(status: int, payload: bytes) -> Iterator[tuple[str, dict[str, Any]]]:
    seen: dict[str, Any] = {}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            seen["path"] = self.path
            seen["auth"] = self.headers.get("Authorization")
            seen["type"] = self.headers.get("Content-Type")
            seen["data"] = self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args: Any) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/v1/listen", seen
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture(autouse=True)
def no_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")


def test_the_default_transport_sends_and_parses_a_real_http_exchange(wav: Path) -> None:
    with serve(200, real_bytes()) as (url, seen):
        transcript = DeepgramSTT(SECRET, "nova-2", base_url=url).transcribe(wav)

    assert transcript == map_deepgram(load("deepgram_sample.json"))
    assert seen["path"].startswith("/v1/listen?model=nova-2")
    assert (seen["auth"], seen["type"], seen["data"]) == (
        f"Token {SECRET}",
        "audio/wav",
        wav.read_bytes(),
    )


def test_the_default_transport_turns_an_http_error_into_a_code(wav: Path) -> None:
    with (
        serve(401, b'{"err_code":"INVALID_AUTH"}') as (url, _),
        pytest.raises(MediaError) as caught,
    ):
        DeepgramSTT(SECRET, "nova-2", base_url=url).transcribe(wav)

    assert caught.value.code == "STT_AUTH_FAILED"


def test_the_default_transport_turns_a_closed_port_into_an_outage(wav: Path) -> None:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]  # nothing listens here once the socket closes

    with pytest.raises(MediaError) as caught:
        DeepgramSTT(SECRET, "nova-2", base_url=f"http://127.0.0.1:{port}/v1/listen").transcribe(wav)

    assert (caught.value.code, caught.value.retryable) == ("STT_PROVIDER_UNAVAILABLE", True)


# --- choosing a provider from settings ------------------------------------------------------


def test_with_no_key_the_default_is_the_mock() -> None:
    assert isinstance(get_stt(MediaSettings()), MockSTT)


def test_a_key_selects_deepgram_with_nova_2_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEEPGRAM_API_KEY", SECRET)

    stt = get_stt(MediaSettings())

    assert isinstance(stt, DeepgramSTT)
    assert stt.model == "nova-2"


def test_the_model_is_a_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEEPGRAM_API_KEY", SECRET)
    monkeypatch.setenv("STT_MODEL", "nova-3")

    stt = get_stt(MediaSettings())

    assert isinstance(stt, DeepgramSTT)
    assert stt.model == "nova-3"


def test_the_speech_to_text_address_is_a_setting(
    monkeypatch: pytest.MonkeyPatch, wav: Path
) -> None:
    """Integration point 6 (no hard-coded paths): STT_BASE_URL is where the audio goes."""
    with serve(200, real_bytes()) as (url, seen):
        monkeypatch.setenv("DEEPGRAM_API_KEY", SECRET)
        monkeypatch.setenv("STT_BASE_URL", url)
        transcript = get_stt(MediaSettings()).transcribe(wav)

    assert transcript == map_deepgram(load("deepgram_sample.json"))
    assert seen["path"].startswith("/v1/listen?model=nova-2")


def test_an_empty_stt_base_url_is_deepgrams_own(monkeypatch: pytest.MonkeyPatch, wav: Path) -> None:
    monkeypatch.setenv("DEEPGRAM_API_KEY", SECRET)
    monkeypatch.setenv("STT_BASE_URL", "")
    stt = get_stt(MediaSettings())
    assert isinstance(stt, DeepgramSTT)
    post = FakePost(payload=real_bytes())
    stt._post = post  # swap the transport; the address is what we are checking
    stt.transcribe(wav)
    assert post.calls[0][0].startswith("https://api.deepgram.com/v1/listen?")


def test_the_training_opt_out_is_on_unless_the_setting_says_otherwise(
    monkeypatch: pytest.MonkeyPatch, wav: Path
) -> None:
    monkeypatch.setenv("DEEPGRAM_API_KEY", SECRET)
    assert MediaSettings().deepgram_mip_opt_out is True

    monkeypatch.setenv("DEEPGRAM_MIP_OPT_OUT", "false")
    settings = MediaSettings()
    assert settings.deepgram_mip_opt_out is False
    stt = get_stt(settings)
    assert isinstance(stt, DeepgramSTT)
    post = FakePost(payload=real_bytes())
    stt._post = post  # swap the transport; the query is what we are checking
    stt.transcribe(wav)
    assert "mip_opt_out" not in parse_qs(urlparse(post.calls[0][0]).query)


def test_asking_for_the_mock_wins_over_a_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEEPGRAM_API_KEY", SECRET)
    monkeypatch.setenv("STT_PROVIDER", "Mock")

    assert isinstance(get_stt(MediaSettings()), MockSTT)


def test_asking_for_deepgram_without_a_key_is_an_auth_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("STT_PROVIDER", "deepgram")

    with pytest.raises(MediaError) as caught:
        get_stt(MediaSettings())

    assert caught.value.code == "STT_AUTH_FAILED"


def test_an_unknown_provider_names_the_allowed_ones(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("STT_PROVIDER", "whisper")

    with pytest.raises(ValueError, match="mock.*deepgram"):
        get_stt(MediaSettings())


def test_the_mock_fixture_path_is_a_setting(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    other = tmp_path / "other.json"
    other.write_bytes(real_bytes("deepgram_nova3_sample.json"))
    monkeypatch.setenv("STT_MOCK_FIXTURE", str(other))

    transcript = get_stt(MediaSettings()).transcribe(tmp_path / "a.wav")

    assert len(transcript.words) == 27


def test_the_default_mock_works_from_the_repo_root() -> None:
    transcript = get_stt(MediaSettings()).transcribe(Path("whatever.wav"))

    assert len(transcript.words) == 31  # tests/fixtures/deepgram_sample.json (nova-2)


def test_the_key_is_hidden_when_settings_are_printed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEEPGRAM_API_KEY", SECRET)

    assert SECRET not in repr(MediaSettings())
    assert SECRET not in str(MediaSettings())


def test_sentence_rules_default_and_come_from_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert MediaSettings().sentence_rules() == SentenceRules(40, 15000, 3)

    monkeypatch.setenv("SENTENCE_MAX_WORDS", "20")
    monkeypatch.setenv("SENTENCE_MAX_MS", "8000")
    monkeypatch.setenv("SENTENCE_MIN_WORDS", "2")

    assert MediaSettings().sentence_rules() == SentenceRules(20, 8000, 2)


def test_impossible_sentence_settings_are_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SENTENCE_MAX_WORDS", "4")  # less than 2 x the default minimum of 3

    with pytest.raises(ValueError):
        MediaSettings().sentence_rules()


# --- which model made the transcript (I9) -------------------------------------------------


def test_deepgram_says_which_model_and_version_made_the_transcript() -> None:
    raw = json.loads((FIXTURES / "deepgram_long.json").read_text(), parse_float=Decimal)
    assert map_deepgram(raw).source == SttSource(
        provider="deepgram", model="nova-2", version="2-general-nova 2024-01-06.5664"
    )


def test_the_mock_says_it_is_the_mock_whatever_its_fixture_says(tmp_path: Path) -> None:
    transcript = MockSTT(FIXTURES / "deepgram_sample.json").transcribe(tmp_path / "a.wav")
    assert transcript.source == SttSource(
        provider="mock", model="deepgram_sample.json", version="fixture"
    )


def test_which_model_made_it_is_not_part_of_the_transcript_s_identity(tmp_path: Path) -> None:
    raw = json.loads((FIXTURES / "deepgram_sample.json").read_text(), parse_float=Decimal)
    real = map_deepgram(raw)
    mock = MockSTT(FIXTURES / "deepgram_sample.json").transcribe(tmp_path / "a.wav")
    assert real == mock and real.sha256() == mock.sha256()
