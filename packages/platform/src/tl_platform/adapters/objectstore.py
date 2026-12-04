from pathlib import Path
from typing import Any

from tl_platform.ports import ObjectExists, ObjectStorePort


def put_once(store: ObjectStorePort, key: str, data: bytes) -> bool:
    """Write-once put that tolerates an identical retry. True if written, False if kept;
    raises ObjectExists if the key holds different bytes (never overwritten)."""
    try:
        store.put(key, data)
        return True
    except ObjectExists:
        if store.get(key) == data:
            return False
        raise


class FsObjectStore:
    def __init__(self, root: str) -> None:
        self._root = Path(root)

    def _path(self, key: str) -> Path:
        p = (self._root / key).resolve()
        if not p.is_relative_to(self._root.resolve()):
            raise ValueError("key escapes store root")
        return p

    def put(self, key: str, data: bytes) -> None:
        p = self._path(key)
        p.parent.mkdir(parents=True, exist_ok=True)
        try:
            with p.open("xb") as f:
                f.write(data)
        except FileExistsError as e:
            raise ObjectExists(key) from e

    def get(self, key: str) -> bytes:
        try:
            return self._path(key).read_bytes()
        except FileNotFoundError as e:
            raise KeyError(key) from e

    def list(self, prefix: str) -> list[str]:
        root = self._root.resolve()
        return sorted(
            k
            for p in root.rglob("*")
            if p.is_file() and (k := p.relative_to(root).as_posix()).startswith(prefix)
        )


class S3ObjectStore:
    def __init__(
        self,
        bucket: str,
        endpoint_url: str | None = None,
        region: str | None = None,
        client: Any = None,
    ) -> None:
        self._bucket, self._endpoint, self._region, self._client = (
            bucket,
            endpoint_url,
            region,
            client,
        )

    def _s3(self) -> Any:
        if self._client is None:  # lazy: no network at construction
            import boto3

            self._client = boto3.client("s3", region_name=self._region, endpoint_url=self._endpoint)
        return self._client

    def put(self, key: str, data: bytes) -> None:
        from botocore.exceptions import ClientError

        try:
            self._s3().put_object(Bucket=self._bucket, Key=key, Body=data, IfNoneMatch="*")
        except ClientError as e:
            if e.response["Error"]["Code"] in ("PreconditionFailed", "ConditionalRequestConflict"):
                raise ObjectExists(key) from e
            raise

    def get(self, key: str) -> bytes:
        from botocore.exceptions import ClientError

        try:
            body: bytes = self._s3().get_object(Bucket=self._bucket, Key=key)["Body"].read()
            return body
        except ClientError as e:
            if e.response["Error"]["Code"] == "NoSuchKey":
                raise KeyError(key) from e
            raise

    def list(self, prefix: str) -> list[str]:
        pages = (
            self._s3().get_paginator("list_objects_v2").paginate(Bucket=self._bucket, Prefix=prefix)
        )
        return sorted(o["Key"] for p in pages for o in p.get("Contents", []))
