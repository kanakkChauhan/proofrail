"""Tests for anchoring extracted text to page word boxes."""

import pytest

from app.domain.anchoring import (
    PageWords,
    WordRef,
    anchor_text,
    build_index,
    words_from_json,
)
from app.domain.errors import ValidationError


def page(page_no: int, *tokens: str) -> PageWords:
    words = tuple(WordRef(t, (10.0 * i, 0.0, 10.0 * i + 8.0, 10.0)) for i, t in enumerate(tokens))
    return PageWords(page_no, words)


def test_single_token_is_anchored_with_its_box() -> None:
    anchor = anchor_text("INV-1", build_index([page(1, "Invoice", "No:", "INV-1")]))
    assert (anchor.status, anchor.kind, anchor.page_no, anchor.match_count) == (
        "anchored",
        "exact",
        1,
        1,
    )
    assert anchor.box == (20.0, 0.0, 28.0, 10.0)


def test_multi_word_value_gets_the_union_box() -> None:
    anchor = anchor_text("Acme Traders", build_index([page(1, "x", "Acme", "Traders", "y")]))
    assert anchor.status == "anchored"
    assert anchor.box == (10.0, 0.0, 28.0, 10.0)


def test_matching_ignores_case_and_unicode_width() -> None:
    index = build_index([page(1, "Total", "123")])
    assert anchor_text("TOTAL", index).status == "anchored"
    assert anchor_text("１２３", index).status == "anchored"


def test_repeated_value_is_ambiguous_and_reports_the_first_match() -> None:
    anchor = anchor_text("900.00", build_index([page(1, "CGST", "900.00", "SGST", "900.00")]))
    assert (anchor.status, anchor.match_count) == ("ambiguous", 2)
    assert anchor.box == (10.0, 0.0, 18.0, 10.0)


def test_value_not_in_the_document_is_unanchored() -> None:
    anchor = anchor_text("INV-9999", build_index([page(1, "INV-1")]))
    assert (anchor.status, anchor.kind, anchor.page_no, anchor.box, anchor.match_count) == (
        "unanchored",
        None,
        None,
        None,
        0,
    )


@pytest.mark.parametrize("raw", ["", "   ", " ".join(["w"] * 31)])
def test_empty_or_oversized_values_are_unanchored(raw: str) -> None:
    assert anchor_text(raw, build_index([page(1, "w")])).status == "unanchored"


def test_glued_single_token_falls_back_to_contained() -> None:
    anchor = anchor_text("1,000.00", build_index([page(1, "Total:", "₹1,000.00")]))
    assert (anchor.status, anchor.kind) == ("anchored", "contained")


def test_contained_fallback_needs_three_characters_and_a_single_token() -> None:
    assert anchor_text("ab", build_index([page(1, "cab")])).status == "unanchored"
    two_words = build_index([page(1, "Grand", "Total11")])
    assert anchor_text("Grand 11", two_words).status == "unanchored"


def test_exact_match_beats_contained() -> None:
    anchor = anchor_text("900", build_index([page(1, "9000", "900")]))
    assert (anchor.kind, anchor.match_count) == ("exact", 1)


def test_match_on_a_later_page_reports_that_page_and_cannot_span_pages() -> None:
    index = build_index([page(1, "Acme"), page(2, "Traders", "INV-2")])
    assert anchor_text("INV-2", index).page_no == 2
    assert anchor_text("Acme Traders", index).status == "unanchored"


def test_words_from_json_round_trip_and_none() -> None:
    parsed = words_from_json(3, [{"text": "a", "box": [1, 2, 3.5, 4]}])
    assert parsed.page_no == 3
    assert parsed.words == (WordRef("a", (1.0, 2.0, 3.5, 4.0)),)
    assert words_from_json(1, None).words == ()


@pytest.mark.parametrize(
    "raw",
    [
        "text",
        [1],
        [{"text": 1, "box": [0, 0, 1, 1]}],
        [{"text": "a", "box": [0, 0, 1]}],
        [{"text": "a", "box": [0, 0, 1, "x"]}],
        [{"text": "a", "box": [0, 0, 1, True]}],
        [{"text": "a"}],
    ],
)
def test_words_from_json_rejects_malformed_data(raw: object) -> None:
    with pytest.raises(ValidationError):
        words_from_json(1, raw)
