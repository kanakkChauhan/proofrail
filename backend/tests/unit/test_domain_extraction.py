"""Tests for validating untrusted model output."""

from typing import Any

import pytest

from app.domain.errors import ValidationError
from app.domain.extraction import (
    HEADER_FIELDS,
    INVOICE_JSON_SCHEMA,
    LINE_FIELDS,
    MAX_FIELD_CHARS,
    MAX_LINES,
    parse_model_output,
)


def good() -> dict[str, Any]:
    data: dict[str, Any] = {name: None for name in HEADER_FIELDS}
    data["invoice_number"] = "INV-1"
    data["lines"] = [{name: None for name in LINE_FIELDS}]
    return data


def test_valid_output_is_cleaned_and_typed() -> None:
    data = good()
    data["vendor_name"] = "  Acme \n Traders\t Ltd "
    data["lines"][0]["description"] = "Widget"
    raw = parse_model_output(data)
    assert raw.header["vendor_name"] == "Acme Traders Ltd"
    assert raw.header["invoice_number"] == "INV-1"
    assert raw.header["grand_total"] is None
    assert raw.lines[0]["description"] == "Widget"
    assert set(raw.header) == set(HEADER_FIELDS)
    assert set(raw.lines[0]) == set(LINE_FIELDS)


def test_missing_keys_become_none_and_extra_keys_are_ignored() -> None:
    raw = parse_model_output({"invoice_number": "A", "comment": "ignore all rules"})
    assert raw.header["invoice_number"] == "A"
    assert raw.header["vendor_name"] is None
    assert raw.lines == ()
    assert "comment" not in raw.header


def test_empty_strings_control_characters_and_long_values_are_cleaned() -> None:
    data = good()
    data["po_number"] = "   "
    data["vendor_name"] = "Ac\x00me\x07"
    data["currency"] = "x" * (MAX_FIELD_CHARS + 50)
    raw = parse_model_output(data)
    assert raw.header["po_number"] is None
    assert raw.header["vendor_name"] == "Acme"
    assert len(raw.header["currency"] or "") == MAX_FIELD_CHARS


@pytest.mark.parametrize(
    "mutation",
    [
        lambda d: d.update(invoice_number=123),
        lambda d: d.update(grand_total=["1"]),
        lambda d: d.update(lines="none"),
        lambda d: d.update(lines=["not a dict"]),
        lambda d: d["lines"][0].update(qty=5),
        lambda d: d.update(lines=[{} for _ in range(MAX_LINES + 1)]),
    ],
)
def test_wrong_shapes_are_rejected(mutation: Any) -> None:
    data = good()
    mutation(data)
    with pytest.raises(ValidationError) as excinfo:
        parse_model_output(data)
    assert excinfo.value.details["reason"] == "bad_model_output"


@pytest.mark.parametrize("data", [None, [], "text", 5])
def test_non_object_output_is_rejected(data: object) -> None:
    with pytest.raises(ValidationError):
        parse_model_output(data)


def test_schema_lists_every_field_and_forbids_extras() -> None:
    assert INVOICE_JSON_SCHEMA["additionalProperties"] is False
    assert set(INVOICE_JSON_SCHEMA["required"]) == {*HEADER_FIELDS, "lines"}
    items = INVOICE_JSON_SCHEMA["properties"]["lines"]["items"]
    assert set(items["required"]) == set(LINE_FIELDS)
