"""A fake HTTP transport for the Groq adapter: no network, no key."""

import json
from typing import Any

Response = tuple[int, bytes] | Exception


def chat_reply(content: Any, usage: dict[str, int] | None = None) -> tuple[int, bytes]:
    """A 200 chat-completions answer whose message content is `content` (JSON-encoded if not str),
    with Groq's `usage` block when given."""
    text = content if isinstance(content, str) else json.dumps(content)
    body: dict[str, Any] = {"choices": [{"message": {"content": text}}]}
    if usage is not None:
        body["usage"] = usage
    return 200, json.dumps(body).encode()


def intent_dict(op: str = "cut", **fields: Any) -> dict[str, Any]:
    """One Intent with every key present, as strict structured outputs return it."""
    base: dict[str, Any] = {
        "op": op,
        "target": None,
        "after": None,
        "factor": None,
        "factor_mode": None,
        "text": None,
        "style": None,
        "min_silence_s": None,
        "preset": None,
        "music_source": None,
        "reason": None,
    }
    return base | fields


def time_target(text: str) -> dict[str, str]:
    return {"kind": "time", "time_text": text}


class FakePost:
    """Plays back `responses` in order and records every request."""

    def __init__(self, *responses: Response) -> None:
        self._responses = list(responses)
        self.calls: list[tuple[str, dict[str, str], dict[str, Any]]] = []

    def __call__(
        self, url: str, headers: dict[str, str], data: bytes, timeout_s: int
    ) -> tuple[int, bytes]:
        self.calls.append((url, headers, json.loads(data)))
        response = self._responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    @property
    def bodies(self) -> list[dict[str, Any]]:
        return [call[2] for call in self.calls]


class FakeSleep:
    def __init__(self) -> None:
        self.calls: list[float] = []

    def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)
