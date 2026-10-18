"""Validation and the error type of the language engine. Pure: no I/O, clock or randomness.

Step 4 adds the validators; the error type is here first because the parser adapters raise it.
"""


class LanguageError(Exception):
    """An instruction that cannot be carried out. `code` is listed in the README error table."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
