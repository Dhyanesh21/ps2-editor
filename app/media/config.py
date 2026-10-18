from pydantic_settings import BaseSettings


class MediaSettings(BaseSettings):
    """Read from the environment (SILENCE_NOISE_DB, SILENCE_MIN_MS, MEDIA_TOOL_TIMEOUT_S).

    These control silence *detection* only; the 250 ms silence shortening is a resolver rule.
    """

    silence_noise_db: int = -30
    silence_min_ms: int = 300
    media_tool_timeout_s: int = 600
