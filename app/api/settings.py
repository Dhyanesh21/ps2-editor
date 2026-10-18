"""API settings, read from the environment only (MAX_UPLOAD_BYTES, REDIS_URL, and so on)."""

from pydantic_settings import BaseSettings


class ApiSettings(BaseSettings):
    # The upload is held in memory while stored, and again in the worker, so keep this modest until
    # ObjectStore can stream (put_file / get_to_path): see .env.example.
    max_upload_bytes: int = 512 * 1024 * 1024
    max_instruction_chars: int = 2000
    result_link_expires_s: int = 3600  # how long a presigned download link works
    redis_url: str = ""  # the RQ queue; REDIS_URL
