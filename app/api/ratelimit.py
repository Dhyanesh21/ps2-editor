"""A fixed-window rate limit per caller, counted in Redis.

One key per caller per window: `INCR` it, and let it expire when the window ends. A fixed window
lets a caller send up to twice the limit across a boundary; for an editing API that is fine, and
it is two commands with no script. If Redis is down the check is skipped (and logged): losing
the limit for a while is better than refusing every request.
"""

import logging
import math
import time
from collections.abc import Callable
from typing import Protocol

from redis.exceptions import RedisError

from app.api.errors import ApiError
from app.api.settings import ApiSettings

log = logging.getLogger(__name__)

clock: Callable[[], float] = time.time  # replaced in tests


class Counter(Protocol):
    def incr(self, name: str) -> int: ...

    def expire(self, name: str, time: int) -> bool | int: ...


def check(counter: Counter, caller: str, settings: ApiSettings) -> None:
    """Count this request for `caller`; raise RATE_LIMITED when it is over the limit."""
    now = clock()
    window = settings.rate_limit_window_s
    index = int(now // window)
    key = f"rl:{caller}:{index}"
    try:
        count = counter.incr(key)
        if count == 1:
            counter.expire(key, window)
    except RedisError:
        log.warning("rate limit not checked: Redis is not available")
        return
    if count > settings.rate_limit_requests:
        retry_after = max(1, math.ceil((index + 1) * window - now))
        raise ApiError(
            "RATE_LIMITED",
            details={
                "limit": settings.rate_limit_requests,
                "window_s": window,
                "retry_after_s": retry_after,
            },
            headers={"Retry-After": str(retry_after)},
        )
