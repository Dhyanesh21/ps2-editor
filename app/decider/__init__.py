from app.decider.base import Decider
from app.decider.llm import LlmDecider
from app.decider.mock import MockDecider
from app.engine.validator import LanguageError
from app.parser.config import LlmSettings
from app.parser.llm import GroqClient, PostFn, SleepFn, UsageMeter

__all__ = ["Decider", "LlmDecider", "MockDecider", "get_decider"]


def get_decider(
    settings: LlmSettings,
    *,
    post: PostFn | None = None,
    sleep: SleepFn | None = None,
    meter: UsageMeter | None = None,
) -> Decider:
    """Same rule as get_parser: empty LLM_PROVIDER = groq if a key is set, otherwise the mock."""
    provider = settings.llm_provider.strip().lower()
    key = settings.groq_api_key.get_secret_value().strip()
    if not provider:
        provider = "groq" if key else "mock"
    if provider == "mock":
        return MockDecider()
    if provider == "groq":
        if not key:
            raise LanguageError("PROVIDER_UNAVAILABLE", "No Groq API key is configured")
        client = GroqClient(
            key,
            post=post,
            sleep=sleep,
            timeout_s=settings.llm_timeout_s,
            backoff_s=settings.llm_backoff_s,
            meter=meter,
        )
        return LlmDecider(client, model=settings.llm_model)
    raise ValueError(f"LLM_PROVIDER must be 'groq' or 'mock', not {settings.llm_provider!r}")
