class MediaError(Exception):
    """A media failure. `.code` is listed in the README error table; `.retryable` says whether
    sending the same file again could succeed (the API error format carries it)."""

    def __init__(self, code: str, message: str, retryable: bool) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.retryable = retryable
