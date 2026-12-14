"""Object storage interface with S3-compatible (SeaweedFS) and in-memory implementations.

Invariants:
- boto3 is synchronous, so every call runs in a worker thread, and callers must never
  call the store inside an open database transaction.
- Keys are content-addressed by the caller (SHA-256), so repeating a put is harmless and
  a failed database transaction leaves only an unreferenced blob.
- Error messages carry an error code only: never credentials or payload bytes.
"""

import asyncio
from collections.abc import Callable
from typing import Any, Protocol

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from app.config import Settings

_NOT_FOUND_CODES = frozenset({"NoSuchKey", "404", "NotFound"})


class ObjectStoreError(Exception):
    """An object store request failed. The message is safe to log."""


class ObjectNotFoundError(ObjectStoreError):
    """The requested object does not exist."""


class ObjectStoreUnavailableError(ObjectStoreError):
    """The object store could not be reached or timed out."""


class ObjectStore(Protocol):
    """Minimal object storage operations used by the application."""

    async def put(self, key: str, data: bytes, *, content_type: str) -> None:
        """Store bytes under a key, replacing any existing object."""
        ...

    async def get(self, key: str) -> bytes:
        """Return the object's bytes or raise ObjectNotFoundError."""
        ...

    async def exists(self, key: str) -> bool:
        """Return whether the object exists."""
        ...

    async def delete(self, key: str) -> None:
        """Delete an object; deleting a missing object is not an error."""
        ...


def map_s3_error(exc: Exception) -> ObjectStoreError:
    """Translate a boto3 failure into a safe ObjectStoreError."""
    if isinstance(exc, ClientError):
        code = str(exc.response.get("Error", {}).get("Code", ""))
        if code in _NOT_FOUND_CODES:
            return ObjectNotFoundError("Object not found.")
        return ObjectStoreError(f"Object store request failed ({code or 'unknown'}).")
    return ObjectStoreUnavailableError("Object store is unreachable.")


class S3ObjectStore:
    """S3-compatible store (SeaweedFS in development) using path-style addressing."""

    def __init__(
        self,
        *,
        endpoint_url: str,
        bucket: str,
        access_key: str,
        secret_key: str,
        region: str,
    ) -> None:
        self._bucket = bucket
        self._client: Any = boto3.client(
            "s3",
            endpoint_url=endpoint_url,
            aws_access_key_id=access_key,
            aws_secret_access_key=secret_key,
            region_name=region,
            config=Config(
                signature_version="s3v4",
                s3={"addressing_style": "path"},
                retries={"max_attempts": 3, "mode": "standard"},
                connect_timeout=5,
                read_timeout=30,
            ),
        )

    @classmethod
    def from_settings(cls, settings: Settings) -> "S3ObjectStore":
        """Build a store from application settings."""
        return cls(
            endpoint_url=settings.s3_endpoint_url,
            bucket=settings.s3_bucket,
            access_key=settings.s3_access_key,
            secret_key=settings.s3_secret_key.get_secret_value(),
            region=settings.s3_region,
        )

    async def _run[T](self, call: Callable[[], T]) -> T:
        try:
            return await asyncio.to_thread(call)
        except (ClientError, BotoCoreError) as exc:
            raise map_s3_error(exc) from None

    async def put(self, key: str, data: bytes, *, content_type: str) -> None:
        def call() -> None:
            self._client.put_object(
                Bucket=self._bucket,
                Key=key,
                Body=data,
                ContentType=content_type,
            )

        await self._run(call)

    async def get(self, key: str) -> bytes:
        def call() -> bytes:
            response = self._client.get_object(Bucket=self._bucket, Key=key)
            body = response["Body"]
            try:
                content: bytes = body.read()
            finally:
                body.close()
            return content

        return await self._run(call)

    async def exists(self, key: str) -> bool:
        def call() -> None:
            self._client.head_object(Bucket=self._bucket, Key=key)

        try:
            await self._run(call)
        except ObjectNotFoundError:
            return False
        return True

    async def delete(self, key: str) -> None:
        def call() -> None:
            self._client.delete_object(Bucket=self._bucket, Key=key)

        await self._run(call)


class InMemoryObjectStore:
    """Dictionary-backed store for unit tests."""

    def __init__(self) -> None:
        self.objects: dict[str, tuple[bytes, str]] = {}

    async def put(self, key: str, data: bytes, *, content_type: str) -> None:
        self.objects[key] = (bytes(data), content_type)

    async def get(self, key: str) -> bytes:
        try:
            return self.objects[key][0]
        except KeyError:
            raise ObjectNotFoundError("Object not found.") from None

    async def exists(self, key: str) -> bool:
        return key in self.objects

    async def delete(self, key: str) -> None:
        self.objects.pop(key, None)
