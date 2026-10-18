"""Callback settings, read from the environment only. Kept apart from the delivery code so the
code that queues a callback (intake, render) can read them without importing the code that sends it.
"""

from pydantic import SecretStr
from pydantic_settings import BaseSettings

JOB_MARGIN_S = 30  # on top of the attempts, for the database and the first connection


class CallbackSettings(BaseSettings):
    callback_hmac_key: SecretStr = SecretStr("")  # empty = callbacks are off
    callback_max_attempts: int = 4
    callback_backoff_s: float = 2.0  # the wait after the first failure; it doubles each time
    callback_timeout_s: int = 10  # per connection and per answer

    @property
    def job_timeout_s(self) -> int:
        """Long enough for every attempt to time out and every wait to run."""
        attempts = max(self.callback_max_attempts, 1)
        waits = self.callback_backoff_s * (2**attempts - 1)
        return int(attempts * (self.callback_timeout_s * 2) + waits + JOB_MARGIN_S)
