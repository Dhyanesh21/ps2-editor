from pydantic_settings import BaseSettings


class StorageSettings(BaseSettings):
    """Read from the environment only. An empty S3_ENDPOINT_URL means real AWS S3."""

    s3_endpoint_url: str = ""
    s3_access_key: str = ""
    s3_secret_key: str = ""
    s3_bucket: str = ""
