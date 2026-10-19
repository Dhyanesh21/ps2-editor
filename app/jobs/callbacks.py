"""Signed callbacks (I3): when a job ends, tell the caller's URL, and let them prove it was us.

The body is the JSON `GET /jobs/{id}` would return. The signature is HMAC-SHA256 of the raw body
bytes under CALLBACK_HMAC_KEY, sent as `X-IncuBrix-Signature: sha256=<hex>`; a receiver recomputes
it over the bytes it got and compares with `verify` (or any constant-time compare).

Delivery is its own RQ job, queued to run once the main job is over (see `enqueue_callback`), so
a slow receiver never holds an intake or a render, and a failed delivery never changes the job's
result: it is retried with a growing wait, then logged and recorded on the `job_callbacks` row.
This is best effort, not a guarantee: after the last try the callback is dropped (state `failed`),
and a receiver can see one twice when our read of its answer timed out, so it should dedupe on
`job_id`.
The URL is checked again here, and the connection goes to the address that passed the check,
because a name can point somewhere else a minute after the request was accepted.
"""

import hashlib
import hmac
import http.client
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy.orm import Session, sessionmaker

from app.api.settings import ApiSettings
from app.api.view import job_view
from app.db import Job, JobCallback, get_session_factory
from app.jobs.callback_config import CallbackSettings
from app.jobs.fetch import RETRY_STATUS, _getaddrinfo, pinned_open, public_addresses, split_url
from app.logs import bind, configure_logging
from app.media.errors import MediaError
from app.storage import get_store
from app.storage.base import ObjectStore

log = logging.getLogger(__name__)

SIGNATURE_HEADER = "X-IncuBrix-Signature"
SCHEME = "sha256="
ENDED = ("done", "failed")

__all__ = ["SIGNATURE_HEADER", "CallbackSettings", "callback_job", "deliver", "sign", "verify"]


def sign(body: bytes, key: str) -> str:
    return SCHEME + hmac.new(key.encode(), body, hashlib.sha256).hexdigest()


def verify(body: bytes, header: str | None, key: str) -> bool:
    """Does `header` belong to `body` under `key`? What a receiver of our callbacks does.

    compare_digest, not ==: `==` stops at the first byte that differs, so a caller who can time
    the answer learns a valid signature one byte at a time.
    """
    if not header or not header.startswith(SCHEME):
        return False
    return hmac.compare_digest(sign(body, key).encode(), header.encode())


@dataclass(frozen=True)
class Outcome:
    delivered: bool
    status: int | None  # the receiver's HTTP status, when there was an answer
    retry: bool
    reason: str  # for the log: never the URL, never a key


def _attempt(
    url: str,
    body: bytes,
    headers: dict[str, str],
    settings: CallbackSettings,
    resolver: Callable[[str, int], list[str]],
    opener: Callable[..., Any],
) -> Outcome:
    try:
        scheme, host, port, path = split_url(url)
        address = public_addresses(host, port, resolver)[0]
        response = opener(
            scheme,
            address,
            host,
            port,
            path,
            settings.callback_timeout_s,
            method="POST",
            body=body,
            headers=headers,
        )
    except MediaError as error:  # not public (never retried), or the name did not resolve
        return Outcome(False, None, error.retryable, error.code)
    except (OSError, http.client.HTTPException) as error:
        return Outcome(False, None, True, type(error).__name__)
    try:
        status: int = response.status
    finally:
        response.close()
    if 200 <= status < 300:
        return Outcome(True, status, False, "delivered")
    # A redirect is not followed (the new address would be unchecked); a 4xx is the receiver's
    # answer, and sending the same thing again will not change it.
    return Outcome(False, status, status >= 500 or status in RETRY_STATUS, f"answered {status}")


def deliver(
    job_id: str,
    *,
    session_factory: "sessionmaker[Session]",
    store: ObjectStore,
    settings: CallbackSettings,
    expires_s: int = 3600,
    resolver: Callable[[str, int], list[str]] = _getaddrinfo,
    opener: Callable[..., Any] = pinned_open,
    sleep: Callable[[float], None] = time.sleep,
) -> str:
    """Send the callback of a job that has ended. -> none | pending | delivered | failed."""
    with bind(job_id=job_id), session_factory() as db:
        record = db.get(JobCallback, job_id)
        if record is None:
            return "none"
        if record.state != "pending":  # sent already (or given up on): never twice
            return record.state
        job = db.get(Job, job_id)
        if job is None or job.status not in ENDED:
            return "pending"
        key = settings.callback_hmac_key.get_secret_value()
        if not key:  # never send what the receiver cannot check
            log.error("callback for job %s not sent: CALLBACK_HMAC_KEY is not set", job_id)
            record.state = "failed"
            db.commit()
            return "failed"
        body = job_view(db, job, store, expires_s).model_dump_json().encode()
        headers = {
            "Content-Type": "application/json",
            SIGNATURE_HEADER: sign(body, key),
            "User-Agent": "incubrix-ps2-callback/1",
        }
        host = urlsplit(record.url).hostname or "?"  # the log shows where, never the query
        attempts = max(settings.callback_max_attempts, 1)
        for attempt in range(1, attempts + 1):
            outcome = _attempt(record.url, body, headers, settings, resolver, opener)
            record.attempts, record.last_status = attempt, outcome.status
            if outcome.delivered:
                record.state = "delivered"
                db.commit()
                log.info("callback for job %s delivered to %s", job_id, host)
                return "delivered"
            db.commit()
            log.warning(
                "callback for job %s to %s failed (attempt %s of %s): %s",
                job_id,
                host,
                attempt,
                attempts,
                outcome.reason,
            )
            if not outcome.retry or attempt == attempts:
                break
            sleep(settings.callback_backoff_s * 2 ** (attempt - 1))
        record.state = "failed"
        db.commit()
        log.warning("callback for job %s to %s given up on", job_id, host)
        return "failed"


def callback_job(job_id: str, correlation_id: str | None = None) -> None:
    """RQ entry point. Whatever goes wrong is logged, never raised: the job being reported on has
    already succeeded or failed, and this one must not change that story."""
    configure_logging()
    try:
        with bind(correlation_id=correlation_id):
            deliver(
                job_id,
                session_factory=get_session_factory(),
                store=get_store(),
                settings=CallbackSettings(),
                expires_s=ApiSettings().result_link_expires_s,
            )
    except Exception:
        log.exception("callback for job %s could not be delivered", job_id)
