"""X-Correlation-Id on every request, one access line per request, and no stack trace for a user.

Pure ASGI, like the body limit, so it also sees the responses other middleware produce (a 413).
It is the outermost layer, so an error nothing else handled ends here as a JSON envelope with the
id in it: the user quotes the id, the operator finds the traceback in the log.
"""

import logging
import re
import time
import uuid

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.api.errors import respond
from app.logs import bind

HEADER = "X-Correlation-Id"
_SAFE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")  # a caller's id goes into our logs: keep it plain

log = logging.getLogger(__name__)
access = logging.getLogger("app.access")


def _incoming(scope: Scope) -> str | None:
    for name, value in scope["headers"]:
        if name == HEADER.lower().encode():
            text: str = value.decode("latin-1")
            return text if _SAFE.match(text) else None
    return None


class CorrelationMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        correlation_id = _incoming(scope) or uuid.uuid4().hex
        scope.setdefault("state", {})["correlation_id"] = correlation_id
        status = 500
        started = False

        async def send_with_id(message: Message) -> None:
            nonlocal status, started
            if message["type"] == "http.response.start":
                started, status = True, message["status"]
                message = {
                    **message,
                    "headers": [
                        *message.get("headers", []),
                        (HEADER.lower().encode(), correlation_id.encode()),
                    ],
                }
            await send(message)

        begun = time.perf_counter()
        with bind(correlation_id=correlation_id):
            try:
                await self.app(scope, receive, send_with_id)
            except Exception:
                log.exception("unhandled error on %s %s", scope["method"], scope["path"])
                if started:
                    raise  # too late to answer: let the server drop the connection
                status = 500
                reply = respond("INTERNAL_ERROR", details={"correlation_id": correlation_id})
                await reply(scope, receive, send_with_id)
            finally:
                access.info(
                    "%s %s %s",
                    scope["method"],
                    scope["path"],
                    status,
                    extra={
                        "fields": {
                            "method": scope["method"],
                            "path": scope["path"],
                            "status": status,
                            "duration_ms": int((time.perf_counter() - begun) * 1000),
                        }
                    },
                )
