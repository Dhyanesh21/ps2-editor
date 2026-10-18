"""Refuse an oversized request body as soon as it passes the limit (I7).

Checking after the body is stored is too late: the framework would already have written every
byte to a temporary file. This is a plain ASGI middleware, so it sees the body as it arrives:
  - a declared Content-Length over the limit is refused before a single byte is read;
  - otherwise the bytes are counted as the route pulls them (this covers chunked requests, which
    declare no length) and the request is refused the moment the count passes the limit.
`limit(scope)` returns the limit in bytes for that request, or None for "not limited".
"""

from collections.abc import Callable, MutableMapping
from typing import Any

from starlette.types import ASGIApp, Receive, Scope, Send

from app.api.errors import respond

Message = MutableMapping[str, Any]


class BodyTooLarge(BaseException):
    """Not an Exception on purpose: FastAPI turns any Exception raised while it reads a JSON body
    into its own 400 "error parsing the body", which would hide the 413. Like CancelledError,
    it passes through `except Exception` and is caught here."""


class BodyLimitMiddleware:
    def __init__(self, app: ASGIApp, limit: Callable[[Scope], int | None]) -> None:
        self.app = app
        self.limit = limit

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        cap = self.limit(scope) if scope["type"] == "http" else None
        if cap is None:
            await self.app(scope, receive, send)
            return
        declared = dict(scope["headers"]).get(b"content-length", b"")
        if declared.isdigit() and int(declared) > cap:
            await self._refuse(scope, receive, send)
            return

        total = 0
        started = False

        async def counted() -> Message:
            nonlocal total
            message = await receive()
            if message["type"] == "http.request":
                total += len(message.get("body", b""))
                if total > cap:
                    raise BodyTooLarge
            return message

        async def tracked(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, counted, tracked)
        except BodyTooLarge:
            if started:  # an answer is already on its way: too late to change it
                raise
            await self._refuse(scope, receive, send)

    @staticmethod
    async def _refuse(scope: Scope, receive: Receive, send: Send) -> None:
        response = respond("PAYLOAD_TOO_LARGE")
        await response(scope, receive, send)
