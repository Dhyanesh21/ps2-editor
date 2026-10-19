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
    # Manifest cost estimate only: model=input/output USD per million tokens, comma-separated.
    # Groq's model pages, read 2026-10-19 (SOURCES.md).
    llm_usd_per_mtok: str = "openai/gpt-oss-120b=0.15/0.60,openai/gpt-oss-20b=0.075/0.30"

    def prices(self) -> dict[str, tuple[float, float]]:
        """model -> (USD per million input tokens, USD per million output tokens)."""
        found: dict[str, tuple[float, float]] = {}
        for entry in self.llm_usd_per_mtok.split(","):
            if not entry.strip():
                continue
            model, _, rates = entry.strip().rpartition("=")
            given, _, taken = rates.partition("/")
            found[model.strip()] = (float(given), float(taken))
        return found

    @field_validator("llm_model", mode="before")
    @classmethod
    def _model_default(cls, value: object) -> object:
        return value or DEFAULT_MODEL

    @field_validator("llm_fallback_model", mode="before")
    @classmethod
    def _fallback_default(cls, value: object) -> object:
        return value or DEFAULT_FALLBACK_MODEL
