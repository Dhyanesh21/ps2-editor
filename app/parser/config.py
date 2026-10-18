from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings

DEFAULT_MODEL = "openai/gpt-oss-120b"
DEFAULT_FALLBACK_MODEL = "openai/gpt-oss-20b"


class LlmSettings(BaseSettings):
    """Read from the environment (LLM_PROVIDER, LLM_MODEL, LLM_FALLBACK_MODEL, GROQ_API_KEY).

    An empty LLM_PROVIDER means: groq if a key is set, otherwise the mock. An empty model name
    (as in .env.example) means the default, so a blank line never sends model="".
    """

    llm_provider: str = ""
    llm_model: str = DEFAULT_MODEL
    llm_fallback_model: str = DEFAULT_FALLBACK_MODEL
    groq_api_key: SecretStr = SecretStr("")
    llm_timeout_s: int = 30
    llm_backoff_s: float = 1.0  # the one short wait after an HTTP 429
    llm_mock_dir: str = "tests/fixtures/parses"

    @field_validator("llm_model", mode="before")
    @classmethod
    def _model_default(cls, value: object) -> object:
        return value or DEFAULT_MODEL

    @field_validator("llm_fallback_model", mode="before")
    @classmethod
    def _fallback_default(cls, value: object) -> object:
        return value or DEFAULT_FALLBACK_MODEL
