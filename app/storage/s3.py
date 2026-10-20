from typing import Any

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from app.storage.base import StorageError

# Short connect timeout and few retries: a dead server should fail fast, not stall startup.
# SigV4 always: botocore still presigns with SigV2 in us-east-1 and for custom endpoints, and S3
# refuses SigV2 on buckets made after June 2020, so those download links would not open.
_BASE = Config(connect_timeout=5, retries={"max_attempts": 2}, signature_version="s3v4")


def build_client(endpoint_url: str, access_key: str, secret_key: str) -> Any:
    """S3 client for SeaweedFS (endpoint set) or real AWS (endpoint empty).

    With an empty endpoint boto3 resolves the endpoint itself. The credentials are the
    configured keys when both are set (a host with no IAM role, such as Lightsail with its
    bucket's keys), else boto3's own chain (environment, shared config, IAM role). With a custom
    endpoint the configured keys are used and addressing is path-style, since `bucket.seaweedfs`
    has no DNS.
    """
    if not endpoint_url:
        # Virtual-hosted on the bucket's regional host: a link signed for the global host gets a
        # 307 from a young bucket outside us-east-1, and the redirect breaks its signature.
        real = _BASE.merge(Config(s3={"addressing_style": "virtual"}))
        if access_key and secret_key:
            return boto3.client(
                "s3", aws_access_key_id=access_key, aws_secret_access_key=secret_key, config=real
            )
        return boto3.client("s3", config=real)
    return boto3.client(
        "s3",
        endpoint_url=endpoint_url,
        aws_access_key_id=access_key,
        aws_secret_access_key=secret_key,
        region_name="us-east-1",  # SeaweedFS ignores the region but boto3 needs one to sign
        config=_BASE.merge(Config(s3={"addressing_style": "path"})),
    )


def _error_status(error: ClientError) -> int:
    return int(error.response.get("ResponseMetadata", {}).get("HTTPStatusCode", 0))


def _wrap(error: Exception, key: str) -> StorageError:
    if isinstance(error, ClientError):
        status = _error_status(error)
        code = error.response.get("Error", {}).get("Code", "")
        if status == 404 or code in ("NoSuchKey", "NoSuchBucket", "404"):
            return StorageError("STORAGE_NOT_FOUND", key)
        if status in (401, 403):
            return StorageError("STORAGE_ACCESS_DENIED", key)
    return StorageError("STORAGE_UNAVAILABLE", f"{key}: {type(error).__name__}")


class S3ObjectStore:
    def __init__(self, client: Any, bucket: str, presign_client: Any = None) -> None:
        self._client = client
        self._bucket = bucket
        # A presigned URL signs its host, so links for outside clients need a client built for
        # the public address; everything else keeps using the internal one.
        self._presign_client = presign_client or client

    def ensure_bucket(self) -> None:
        """Create the bucket only if it is genuinely missing (404), never on a 403."""
        try:
            self._client.head_bucket(Bucket=self._bucket)
            return
        except (ClientError, BotoCoreError) as error:
            problem = _wrap(error, self._bucket)
            if problem.code != "STORAGE_NOT_FOUND":
                raise problem from error
        try:
            kwargs: dict[str, Any] = {"Bucket": self._bucket}
            region = self._client.meta.region_name
            if region != "us-east-1":
                kwargs["CreateBucketConfiguration"] = {"LocationConstraint": region}
            self._client.create_bucket(**kwargs)
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") != "BucketAlreadyOwnedByYou":
                raise _wrap(error, self._bucket) from error
        except BotoCoreError as error:
            raise _wrap(error, self._bucket) from error

    def put_bytes(self, key: str, data: bytes) -> None:
        try:
            self._client.put_object(Bucket=self._bucket, Key=key, Body=data)
        except (ClientError, BotoCoreError) as error:
            raise _wrap(error, key) from error

    def get_bytes(self, key: str) -> bytes:
        try:
            body: bytes = self._client.get_object(Bucket=self._bucket, Key=key)["Body"].read()
        except (ClientError, BotoCoreError) as error:
            raise _wrap(error, key) from error
        return body

    def exists(self, key: str) -> bool:
        try:
            self._client.head_object(Bucket=self._bucket, Key=key)
        except (ClientError, BotoCoreError) as error:
            problem = _wrap(error, key)
            if problem.code == "STORAGE_NOT_FOUND":
                return False
            raise problem from error
        return True

    def url(self, key: str, expires_s: int = 3600) -> str:
        url: str = self._presign_client.generate_presigned_url(
            "get_object",
            Params={"Bucket": self._bucket, "Key": key},
            ExpiresIn=expires_s,
        )
        return url
