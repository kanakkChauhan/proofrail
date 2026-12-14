"""Unit tests for the in-memory object store and S3 error mapping (no network)."""

import pytest
from botocore.exceptions import ClientError, EndpointConnectionError

from app.storage.object_store import (
    InMemoryObjectStore,
    ObjectNotFoundError,
    ObjectStoreError,
    ObjectStoreUnavailableError,
    map_s3_error,
)


async def test_in_memory_round_trip_and_overwrite() -> None:
    store = InMemoryObjectStore()
    await store.put("k", b"one", content_type="application/pdf")
    assert await store.get("k") == b"one"
    await store.put("k", b"two", content_type="application/pdf")
    assert await store.get("k") == b"two"
    assert await store.exists("k") is True


async def test_in_memory_missing_key_and_delete_are_safe() -> None:
    store = InMemoryObjectStore()
    assert await store.exists("missing") is False
    with pytest.raises(ObjectNotFoundError):
        await store.get("missing")
    await store.delete("missing")
    await store.put("k", b"x", content_type="image/png")
    await store.delete("k")
    assert await store.exists("k") is False


def _client_error(code: str) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": "secret-looking text"}}, "GetObject")


@pytest.mark.parametrize("code", ["NoSuchKey", "404", "NotFound"])
def test_not_found_codes_map_to_object_not_found(code: str) -> None:
    assert isinstance(map_s3_error(_client_error(code)), ObjectNotFoundError)


def test_other_client_errors_keep_only_the_code() -> None:
    mapped = map_s3_error(_client_error("AccessDenied"))
    assert type(mapped) is ObjectStoreError
    assert "AccessDenied" in str(mapped)
    assert "secret-looking text" not in str(mapped)


def test_connection_failures_map_to_unavailable() -> None:
    mapped = map_s3_error(EndpointConnectionError(endpoint_url="http://127.0.0.1:1"))
    assert isinstance(mapped, ObjectStoreUnavailableError)
