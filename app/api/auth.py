"""Bearer-token auth and the route class every /api/v1 route uses (I3).

One shared token (API_TOKEN) identifies the caller. The order is the point: a request is
authenticated first, then counted against the rate limit, and only then does the idempotency
layer read its body and claim its key, so a caller who is not let in costs us almost nothing and
cannot fill the idempotency table.
"""

import hashlib
import hmac
import logging
from collections.abc import Awaitable, Callable

from fastapi import Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.security import HTTPBearer

from app.api import ratelimit
from app.api.deps import get_api_settings, get_rate_store, resolve
from app.api.errors import ApiError
from app.api.idempotency import IdempotentRoute
from app.api.settings import ApiSettings

log = logging.getLogger(__name__)

# Only describes the scheme in openapi.yaml; the check itself is `authenticate`.
bearer = HTTPBearer(auto_error=False, description="The API_TOKEN of this service.")


def _digest(text: str) -> bytes:
    return hashlib.sha256(text.encode()).digest()


def caller_id(token: str) -> str:
    """Who is calling, as a short stable name that is safe to store and to log."""
    return hashlib.sha256(b"caller:" + token.encode()).hexdigest()[:16]


def _refused() -> ApiError:
    return ApiError("UNAUTHORIZED", headers={"WWW-Authenticate": "Bearer"})


def authenticate(request: Request, settings: ApiSettings) -> str:
    """-> the caller id, or raise UNAUTHORIZED. Missing, malformed and wrong all look the same."""
    wanted = settings.api_token.get_secret_value()
    if not wanted:  # closed by default: no token configured means nobody is let in
        log.error("API_TOKEN is not set, so every authenticated request is refused")
        raise _refused()
    scheme, _, given = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not given or " " in given:
        raise _refused()
    # Digests, so the inputs are the same length and the comparison reveals neither the token
    # nor its length; compare_digest, so it takes the same time wherever they differ.
    if not hmac.compare_digest(_digest(given), _digest(wanted)):
        raise _refused()
    return caller_id(wanted)


class ProtectedRoute(IdempotentRoute):
    """Authenticate, then rate limit, then everything the idempotent route does."""

    def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
        inner = super().get_route_handler()

        async def handler(request: Request) -> Response:
            settings = resolve(request, get_api_settings)
            caller = authenticate(request, settings)
            request.state.caller = caller  # the idempotency layer keeps its keys under this
            counter = resolve(request, get_rate_store)
            await run_in_threadpool(ratelimit.check, counter, caller, settings)
            return await inner(request)

        return handler
