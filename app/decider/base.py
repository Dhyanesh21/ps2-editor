"""The decider: small judgement calls the rules cannot make.

Answers are IDs and numbers, never free text, and never a time:
  yes_no      -> True / False / None (unclear)
  yes_no_many -> {item id: True / False / None}, every item in ONE call
  pick_one    -> the option_id of the chosen Option, or None
  score       -> {candidate id: 0..1} for how well each candidate fits a query
"""

from collections.abc import Sequence
from typing import Protocol

from app.engine.models import Option


class Decider(Protocol):
    def yes_no(self, question: str, text: str) -> bool | None: ...

    def yes_no_many(
        self, question: str, items: Sequence[tuple[str, str]]
    ) -> dict[str, bool | None]: ...

    def pick_one(self, text: str, options: Sequence[Option]) -> str | None: ...

    def score(self, query: str, candidates: Sequence[tuple[str, str]]) -> dict[str, float]: ...
