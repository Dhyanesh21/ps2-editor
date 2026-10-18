"""The error the job layer raises for a request it cannot serve."""

from typing import Any


class ServiceError(Exception):
    """A request the API cannot serve. `.code` is listed in the README error table."""

    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.details = details or {}
