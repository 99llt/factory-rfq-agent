from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from importlib import import_module
from typing import Any, BinaryIO, cast

from factory_rfq.files.ports import ReadableStream


class S3ObjectStore:
    """S3-compatible object storage adapter, including MinIO endpoints."""

    def __init__(self, *, client: Any, bucket: str, prefix: str = "") -> None:
        if not bucket.strip():
            raise ValueError("bucket must not be empty")
        self._client = client
        self._bucket = bucket
        self._prefix = prefix.strip("/")

    @classmethod
    def from_boto3(
        cls,
        *,
        bucket: str,
        prefix: str = "",
        endpoint_url: str | None = None,
        region_name: str | None = None,
        access_key_id: str | None = None,
        secret_access_key: str | None = None,
        use_ssl: bool = True,
    ) -> S3ObjectStore:
        boto3 = import_module("boto3")
        options: dict[str, Any] = {"use_ssl": use_ssl}
        if endpoint_url is not None:
            options["endpoint_url"] = endpoint_url
        if region_name is not None:
            options["region_name"] = region_name
        if access_key_id is not None:
            options["aws_access_key_id"] = access_key_id
        if secret_access_key is not None:
            options["aws_secret_access_key"] = secret_access_key
        return cls(
            client=boto3.client("s3", **options),
            bucket=bucket,
            prefix=prefix,
        )

    def put_stream(self, key: str, stream: ReadableStream, *, media_type: str) -> None:
        self._client.upload_fileobj(
            stream,
            self._bucket,
            self._object_key(key),
            ExtraArgs={"ContentType": media_type},
        )

    @contextmanager
    def open_read(self, key: str) -> Iterator[BinaryIO]:
        response = self._client.get_object(Bucket=self._bucket, Key=self._object_key(key))
        body = cast(BinaryIO, response["Body"])
        try:
            yield body
        finally:
            body.close()

    def move(self, source_key: str, destination_key: str) -> None:
        source = self._object_key(source_key)
        destination = self._object_key(destination_key)
        self._client.copy_object(
            Bucket=self._bucket,
            Key=destination,
            CopySource={"Bucket": self._bucket, "Key": source},
            MetadataDirective="COPY",
        )
        self._client.delete_object(Bucket=self._bucket, Key=source)

    def _object_key(self, key: str) -> str:
        normalized_key = key.lstrip("/")
        if self._prefix:
            return f"{self._prefix}/{normalized_key}"
        return normalized_key
