from functools import lru_cache

from app.storage.config import StorageSettings
from app.storage.s3 import S3ObjectStore, build_client


@lru_cache(maxsize=1)
def get_store() -> S3ObjectStore:
    """The process-wide store, built once from the S3_* environment variables."""
    settings = StorageSettings()
    client = build_client(settings.s3_endpoint_url, settings.s3_access_key, settings.s3_secret_key)
    public = settings.s3_public_endpoint_url
    presign = (
        build_client(public, settings.s3_access_key, settings.s3_secret_key) if public else None
    )
    return S3ObjectStore(client, settings.s3_bucket, presign_client=presign)
