"""API settings, read from the environment only (MAX_UPLOAD_BYTES, REDIS_URL, and so on)."""

from pydantic import SecretStr
from pydantic_settings import BaseSettings


class ApiSettings(BaseSettings):
    # The upload is held in memory while stored, and again in the worker, so keep this modest until
    # ObjectStore can stream (put_file / get_to_path): see .env.example.
    max_upload_bytes: int = 512 * 1024 * 1024
    max_instruction_chars: int = 2000
    result_link_expires_s: int = 3600  # how long a presigned download link works
    redis_url: str = ""  # the RQ queue; REDIS_URL
    max_json_bytes: int = 1024 * 1024  # every POST other than the upload
    idempotency_ttl_s: int = 24 * 3600  # how long a finished Idempotency-Key replays its answer
    idempotency_lock_s: int = 300  # how long an unfinished one blocks a duplicate
    api_token: SecretStr = SecretStr("")  # every /api/v1 route needs it; empty = nobody gets in
    rate_limit_requests: int = 120  # per caller per window
    rate_limit_window_s: int = 60
    ready_timeout_s: float = 3.0  # each /ready check; a hung dependency is reported, not waited for
