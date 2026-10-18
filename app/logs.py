"""Structured JSON logs (I8): one object per line, with the correlation id and job id when known.

Two context variables carry the ids, so any `log.info(...)` inside a request or a job picks them
up without being passed anything. Secrets are removed from the finished line, so it does not
matter whether one reached a message, an argument or a traceback.
"""

import json
import logging
import os
import re
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from urllib.parse import urlsplit

from pydantic_settings import BaseSettings

_correlation_id: ContextVar[str | None] = ContextVar("correlation_id", default=None)
_job_id: ContextVar[str | None] = ContextVar("job_id", default=None)

REDACTED = "[REDACTED]"
# API_TOKEN, CALLBACK_HMAC_KEY, GROQ_API_KEY, S3_SECRET_KEY, POSTGRES_PASSWORD, and so on.
_SECRET_NAME = re.compile(r"(TOKEN|SECRET|PASSWORD|_KEY)$")
_MIN_SECRET_CHARS = 4  # a one-letter value would mangle every line it appears in


class LogSettings(BaseSettings):
    log_level: str = "INFO"


def current_correlation_id() -> str | None:
    return _correlation_id.get()


@contextmanager
def bind(*, correlation_id: str | None = None, job_id: str | None = None) -> Iterator[None]:
    """Attach ids to every line logged inside the block. None leaves the current value alone."""
    tokens = []
    if correlation_id is not None:
        tokens.append((_correlation_id, _correlation_id.set(correlation_id)))
    if job_id is not None:
        tokens.append((_job_id, _job_id.set(job_id)))
    try:
        yield
    finally:
        for variable, token in reversed(tokens):
            variable.reset(token)


def secret_values() -> list[str]:
    """The values of the secret settings, read now so one set after start-up is covered too."""
    found: set[str] = set()
    for name, value in os.environ.items():
        if _SECRET_NAME.search(name):
            found.add(value)
        elif name.endswith("_URL"):  # postgresql://user:password@host/db
            try:
                password = urlsplit(value).password
            except ValueError:
                password = None
            if password:
                found.add(password)
    return sorted((v for v in found if len(v) >= _MIN_SECRET_CHARS), key=len, reverse=True)


def redact(text: str) -> str:
    for secret in secret_values():
        text = text.replace(secret, REDACTED)
        escaped = json.dumps(secret)[1:-1]  # how it looks inside a JSON string
        if escaped != secret:
            text = text.replace(escaped, REDACTED)
    return text


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        moment = datetime.fromtimestamp(record.created, UTC)
        line: dict[str, object] = {
            "timestamp": moment.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if (correlation_id := _correlation_id.get()) is not None:
            line["correlation_id"] = correlation_id
        if (job_id := _job_id.get()) is not None:
            line["job_id"] = job_id
        fields = getattr(record, "fields", None)
        if isinstance(fields, dict):
            line.update(fields)
        if record.exc_info:
            line["exception"] = self.formatException(record.exc_info)
        return redact(json.dumps(line, ensure_ascii=False, default=str))


def configure_logging() -> None:
    """JSON on stdout for everything, once. Safe to call again (every job calls it)."""
    root = logging.getLogger()
    root.setLevel(LogSettings().log_level.upper())
    if any(isinstance(handler.formatter, JsonFormatter) for handler in root.handlers):
        return
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root.handlers = [handler]
    for name in ("uvicorn", "uvicorn.error"):  # their lines become JSON too
        logging.getLogger(name).handlers = []
        logging.getLogger(name).propagate = True
    logging.getLogger("uvicorn.access").disabled = True  # replaced by the app.access line
