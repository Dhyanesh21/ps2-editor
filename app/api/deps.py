"""What the routes depend on. Tests replace these with fakes (`dependency_overrides`)."""

from collections.abc import Callable, Iterator
from functools import lru_cache
from typing import Annotated

from fastapi import Depends, Request
from redis import Redis
from rq import Queue
from sqlalchemy.orm import Session, sessionmaker

from app.api.settings import ApiSettings
from app.db import get_session_factory
from app.decider import get_decider
from app.engine.apply import Deps
from app.jobs.callback_config import CallbackSettings
from app.parser import timeexpr
from app.parser.cache import DbParseCache
from app.parser.config import LlmSettings
from app.parser.llm import get_parser
from app.parser.router import route


@lru_cache
def get_api_settings() -> ApiSettings:
    return ApiSettings()


def resolve[T](request: Request, dependency: Callable[[], T]) -> T:
    """Call a dependency outside `Depends` (a route class has no injection), honouring overrides."""
    chosen: Callable[[], T] = request.app.dependency_overrides.get(dependency, dependency)
    return chosen()


def get_sessions() -> "sessionmaker[Session]":
    return get_session_factory()


@lru_cache
def _queue() -> Queue:
    return Queue(connection=Redis.from_url(get_api_settings().redis_url))


def get_queue() -> Queue:
    return _queue()


def get_rate_store() -> Redis:
    """The Redis the queue already uses; the rate limiter needs two commands from it."""
    return get_queue().connection


@lru_cache
def get_ready_redis() -> Redis:
    """A connection of its own for /ready, with short timeouts: a hung Redis must not hang it."""
    settings = get_api_settings()
    timeout = settings.ready_timeout_s
    return Redis.from_url(
        settings.redis_url, socket_connect_timeout=timeout, socket_timeout=timeout
    )


def get_callback_settings() -> CallbackSettings:
    return CallbackSettings()


def get_editing_deps() -> Deps:
    settings = LlmSettings()
    return Deps(
        route=route,
        parser=get_parser(settings, cache=DbParseCache(get_session_factory())),
        decider=get_decider(settings),
        parse_time=timeexpr.parse,
    )


def db_session(
    sessions: Annotated["sessionmaker[Session]", Depends(get_sessions)],
) -> Iterator[Session]:
    with sessions() as session:
        yield session
