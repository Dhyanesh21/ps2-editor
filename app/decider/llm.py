"""The decider on a real model. Same Groq client and strict schemas as the parser.

A garbled answer is "unclear" (None / 0.0), never an error: the caller asks the user again.
Only an outage raises (LanguageError PROVIDER_UNAVAILABLE).
"""

from collections.abc import Sequence
from typing import Literal

from pydantic import ValidationError

from app.engine.models import Option, Strict
from app.parser.llm import BadOutput, GroqClient, strict_schema


class _Pick(Strict):
    option_id: str | None


class _YesNo(Strict):
    answer: Literal["yes", "no", "unclear"]


class _ScoreItem(Strict):
    id: str
    score: float


class _Scores(Strict):
    scores: list[_ScoreItem]


_SYSTEM = (
    "You make one small decision for a video editing assistant. Answer only with the JSON asked "
    "for. Never invent ids: use only the ids you are given."
)


class LlmDecider:
    def __init__(self, client: GroqClient, *, model: str) -> None:
        self._client = client
        self._model = model

    def _ask(self, name: str, schema_model: type[Strict], user: str) -> Strict | None:
        try:
            raw = self._client.chat_json(
                model=self._model,
                system=_SYSTEM,
                user=user,
                name=name,
                schema=strict_schema(schema_model),
            )
            return schema_model.model_validate(raw)
        except (BadOutput, ValidationError):
            return None

    def yes_no(self, question: str, text: str) -> bool | None:
        reply = self._ask(
            "yes_no",
            _YesNo,
            f"Question asked: {question}\nUser reply: {text}\n"
            'Did the user say yes, no, or is it unclear? Answer "yes", "no" or "unclear".',
        )
        if not isinstance(reply, _YesNo) or reply.answer == "unclear":
            return None
        return reply.answer == "yes"

    def pick_one(self, text: str, options: Sequence[Option]) -> str | None:
        listing = "\n".join(f"- {o.option_id}: {o.label}" for o in options)
        reply = self._ask(
            "pick_one",
            _Pick,
            f"Options:\n{listing}\nUser reply: {text}\n"
            "Which option did the user choose? Give its id, or null if none or unclear.",
        )
        if not isinstance(reply, _Pick):
            return None
        return reply.option_id if reply.option_id in {o.option_id for o in options} else None

    def score(self, query: str, candidates: Sequence[tuple[str, str]]) -> dict[str, float]:
        listing = "\n".join(f"- {cid}: {text}" for cid, text in candidates)
        reply = self._ask(
            "score",
            _Scores,
            f"Topic: {query}\nCandidates:\n{listing}\n"
            "For each candidate id give 0 to 1: how much it is about the topic (1 = clearly).",
        )
        scores = {cid: 0.0 for cid, _ in candidates}
        if isinstance(reply, _Scores):
            for item in reply.scores:
                if item.id in scores:
                    scores[item.id] = min(1.0, max(0.0, item.score))
        return scores
