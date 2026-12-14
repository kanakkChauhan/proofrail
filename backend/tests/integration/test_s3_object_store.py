"""Integration tests against the real SeaweedFS S3 endpoint.

Skipped when the endpoint is unreachable. Requires the bucket (default proofrail-dev)
to exist; run with `cd backend && uv run pytest tests/integration`.
"""

import os
from collections.abc import AsyncIterator
from uuid import uuid4

import pytest

from app.config import get_settings
from app.storage.object_store import (
    ObjectNotFoundError,
    ObjectStoreError,
    ObjectStoreUnavailableError,
    S3ObjectStore,
)


@pytest.fixture
async def store() -> AsyncIterator[S3ObjectStore]:
    s3 = S3ObjectStore.from_settings(get_settings())
    try:
        await s3.exists(f"tests/{uuid4().hex}/probe")
    except ObjectStoreUnavailableError:
        pytest.skip("SeaweedFS S3 endpoint is not reachable")
    yield s3


async def test_round_trip_overwrite_and_delete(store: S3ObjectStore) -> None:
    key = f"tests/{uuid4().hex}/blob"
    payload = os.urandom(3 * 1024 * 1024)
    try:
        await store.put(key, payload, content_type="application/pdf")
        assert await store.exists(key) is True
        assert await store.get(key) == payload

        await store.put(key, b"replaced", content_type="application/pdf")
        assert await store.get(key) == b"replaced"
    finally:
        await store.delete(key)
    assert await store.exists(key) is False
    with pytest.raises(ObjectNotFoundError):
        await store.get(key)
    await store.delete(key)


async def test_wrong_secret_is_rejected_by_the_store(store: S3ObjectStore) -> None:
    settings = get_settings()
    bad = S3ObjectStore(
        endpoint_url=settings.s3_endpoint_url,
        bucket=settings.s3_bucket,
        access_key=settings.s3_access_key,
        secret_key="wrong-secret-value",
        region=settings.s3_region,
    )
    key = f"tests/{uuid4().hex}/denied"
    with pytest.raises(ObjectStoreError) as excinfo:
        await bad.put(key, b"x", content_type="application/pdf")
    assert not isinstance(excinfo.value, ObjectStoreUnavailableError)
    assert not isinstance(excinfo.value, ObjectNotFoundError)


async def test_unreachable_endpoint_raises_unavailable() -> None:
    dead = S3ObjectStore(
        endpoint_url="http://127.0.0.1:1",
        bucket="nope",
        access_key="a",
        secret_key="b",
        region="us-east-1",
    )
    with pytest.raises(ObjectStoreUnavailableError):
        await dead.exists("anything")
