from app.decider.base import Decider
from app.decider.llm import LlmDecider
from app.decider.mock import MockDecider
from app.parser.config import LlmSettings
from app.parser.llm import PostFn, SleepFn, UsageMeter, chat_client

__all__ = ["Decider", "LlmDecider", "MockDecider", "get_decider"]


def get_decider(
    settings: LlmSettings,
    *,
    post: PostFn | None = None,
    sleep: SleepFn | None = None,
    meter: UsageMeter | None = None,
) -> Decider:
    """Same rule as get_parser (LlmSettings.provider): the mock, or the configured provider."""
    if settings.provider() == "mock":
        return MockDecider()
    client = chat_client(settings, post=post, sleep=sleep, meter=meter)
    return LlmDecider(client, model=settings.llm_model)
