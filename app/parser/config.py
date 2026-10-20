from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings

DEFAULT_MODEL = "openai/gpt-oss-120b"
DEFAULT_FALLBACK_MODEL = "openai/gpt-oss-20b"
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
GROQ_LICENCE = (
    "Model weights: Apache-2.0 (openai/gpt-oss family). API use: Groq Services Agreement "
    "(https://console.groq.com/docs/legal/services-agreement)"
)
LICENCE_NOT_DECLARED = "not declared: set LLM_LICENCE to the provider's terms"
PROVIDERS = ("groq", "openai_compat", "mock")  # openai_compat: any OpenAI-style chat API (ADR-0015)


class LlmSettings(BaseSettings):
    """Read from the environment (LLM_PROVIDER, LLM_BASE_URL, LLM_API_KEY, LLM_MODEL, ...).

    The provider is a choice in .env alone (ADR-0015): `groq`, `openai_compat` (any provider with
    the OpenAI chat-completions API and strict JSON-schema output, at LLM_BASE_URL) or `mock`.
    An empty LLM_PROVIDER means: no key -> the mock; a key and LLM_BASE_URL -> openai_compat; a key
    only -> groq. LLM_API_KEY is the key; GROQ_API_KEY is still read when it is empty. An empty
    model name (as in .env.example) means the default, so a blank line never sends model="".
    """

    llm_provider: str = ""
    llm_base_url: str = ""
    llm_api_key: SecretStr = SecretStr("")
    llm_licence: str = ""
    llm_model: str = DEFAULT_MODEL
    llm_fallback_model: str = DEFAULT_FALLBACK_MODEL
    groq_api_key: SecretStr = SecretStr("")
    llm_timeout_s: int = 30
    llm_backoff_s: float = 1.0  # the one short wait after an HTTP 429
    llm_mock_dir: str = "tests/fixtures/parses"
    # Manifest cost estimate only: model=input/output USD per million tokens, comma-separated.
    # Groq's model pages, read 2026-10-19 (SOURCES.md).
    llm_usd_per_mtok: str = "openai/gpt-oss-120b=0.15/0.60,openai/gpt-oss-20b=0.075/0.30"

    def api_key(self) -> str:
        return (
            self.llm_api_key.get_secret_value().strip()
            or self.groq_api_key.get_secret_value().strip()
        )

    def provider(self) -> str:
        """The adapter in use, by the one rule the parser, decider and manifest all share."""
        named = self.llm_provider.strip().lower()
        if named:
            return named
        if not self.api_key():
            return "mock"
        return "openai_compat" if self.llm_base_url.strip() else "groq"

    def base_url(self) -> str:
        return self.llm_base_url.strip() or (GROQ_URL if self.provider() == "groq" else "")

    def licence(self) -> str:
        return self.llm_licence.strip() or (
            GROQ_LICENCE if self.provider() == "groq" else LICENCE_NOT_DECLARED
        )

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
