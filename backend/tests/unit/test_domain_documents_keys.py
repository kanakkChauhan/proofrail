"""Unit tests for upload doc types, MIME mapping and page keys."""

from uuid import UUID

import pytest

from app.domain.documents import (
    MIME_BY_KIND,
    UPLOAD_DOC_TYPES,
    build_page_key,
    check_doc_type,
    kind_for_mime,
)
from app.domain.errors import ValidationError

ORG = UUID("12345678-1234-5678-1234-567812345678")
VERSION = UUID("87654321-4321-8765-4321-876543218765")


@pytest.mark.parametrize("doc_type", sorted(UPLOAD_DOC_TYPES))
def test_allowed_doc_types_are_accepted(doc_type: str) -> None:
    check_doc_type(doc_type)


@pytest.mark.parametrize("doc_type", ["email", "", "Invoice", "invoice ", "../x"])
def test_other_doc_types_are_rejected(doc_type: str) -> None:
    with pytest.raises(ValidationError) as excinfo:
        check_doc_type(doc_type)
    assert excinfo.value.details["reason"] == "bad_doc_type"


def test_kind_for_mime_round_trips_every_kind() -> None:
    for kind, mime in MIME_BY_KIND.items():
        assert kind_for_mime(mime) == kind


def test_kind_for_mime_rejects_unknown_types() -> None:
    with pytest.raises(ValidationError):
        kind_for_mime("application/zip")


def test_page_key_is_zero_padded_and_scoped() -> None:
    assert build_page_key(ORG, VERSION, 7) == f"orgs/{ORG}/pages/{VERSION}/007.png"
    assert build_page_key(ORG, VERSION, 30).endswith("/030.png")


@pytest.mark.parametrize("page_no", [0, -1])
def test_page_key_rejects_non_positive_pages(page_no: int) -> None:
    with pytest.raises(ValidationError):
        build_page_key(ORG, VERSION, page_no)
