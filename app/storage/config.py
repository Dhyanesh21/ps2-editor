from pydantic_settings import BaseSettings


class StorageSettings(BaseSettings):
    """Read from the environment only. An empty S3_ENDPOINT_URL means real AWS S3.

    S3_PUBLIC_ENDPOINT_URL is the address a client outside Docker can reach (download links are
    signed for it). Empty = the links use S3_ENDPOINT_URL, which is right for AWS S3.
    """

    s3_endpoint_url: str = ""
    s3_public_endpoint_url: str = ""
    s3_access_key: str = ""
    s3_secret_key: str = ""
    s3_bucket: str = ""
