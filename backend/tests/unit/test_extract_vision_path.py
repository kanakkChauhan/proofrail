"""A scan goes to vision only when the real gateway and a store are available."""

from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

import pytest

from app.ai.fake_gateway import FakeGateway
from app.config import Settings
from app.domain.anchoring import PageWords
from app.domain.errors import ValidationError
from app.domain.extraction import HEADER_FIELDS
from app.evaluation.fixtures import BASE_LINES, make_pages
from app.services.extract import InvoiceExtractor
from app.storage.object_store import InMemoryObjectStore

JOB = cast("Any", SimpleNamespace(org_id=uuid4()))
SCAN = [PageWords(1, ())]


def answer() -> dict[str, Any]:
    data: dict[str, Any] = {name: None for name in HEADER_FIELDS}
    data.update(invoice_number="INV-9", grand_total="1,180.00")
    data["lines"] = []
    return data


class Probe(InvoiceExtractor):
    async def _image_keys(self, org_id: UUID, version_id: UUID) -> list[str]:
        return ["p1", "p2"]


def probe(settings: Settings, store: InMemoryObjectStore | None, gateway: FakeGateway) -> Probe:
    return Probe(cast("Any", None), settings, gateway, store=store)


async def filled_store() -> InMemoryObjectStore:
    store = InMemoryObjectStore()
    await store.put("p1", b"one", content_type="image/png")
    await store.put("p2", b"two", content_type="image/png")
    return store


async def test_a_scan_is_transcribed_from_page_images_with_the_real_gateway() -> None:
    gateway = FakeGateway([answer()])
    extractor = probe(Settings(ai_gateway="gemini"), await filled_store(), gateway)
    outcome = await extractor._extract(JOB, uuid4(), SCAN, gateway)
    assert outcome.strategy == "vision"
    assert gateway.requests[0].images == (("image/png", b"one"), ("image/png", b"two"))


async def test_the_offline_gateway_never_uses_vision() -> None:
    gateway = FakeGateway([answer()])
    extractor = probe(Settings(), None, gateway)
    with pytest.raises(ValidationError) as excinfo:
        await extractor._extract(JOB, uuid4(), SCAN, gateway)
    assert excinfo.value.details["reason"] == "no_text_layer"
    assert gateway.requests == []


async def test_a_missing_page_image_is_a_permanent_failure() -> None:
    store = InMemoryObjectStore()
    await store.put("p1", b"one", content_type="image/png")
    gateway = FakeGateway([answer()])
    extractor = probe(Settings(ai_gateway="gemini"), store, gateway)
    with pytest.raises(Exception, match="page image missing") as excinfo:
        await extractor._extract(JOB, uuid4(), SCAN, gateway)
    assert type(excinfo.value).__name__ == "PermanentJobError"


async def test_pages_with_a_text_layer_send_no_images() -> None:
    gateway = FakeGateway([answer()])
    extractor = probe(Settings(ai_gateway="gemini"), await filled_store(), gateway)
    outcome = await extractor._extract(JOB, uuid4(), make_pages(BASE_LINES), gateway)
    assert outcome.strategy != "vision"
    assert gateway.requests[0].images == ()
