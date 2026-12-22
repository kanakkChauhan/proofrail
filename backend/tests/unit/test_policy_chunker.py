"""Unit tests for deterministic policy section chunking and offsets."""

import pytest

from app.policy.chunker import chunk_policy_text


def test_chunks_preserve_headings_citations_and_exact_offsets() -> None:
    body = (
        "# Approval Limits\n"
        "Invoices up to INR 50,000 require one approver.\n\n"
        "Invoices above INR 50,000 require controller sign-off.\n\n"
        "## Vendor Bank Changes\n"
        "All bank account changes require out-of-band keypad verification.\n"
    )
    chunks = chunk_policy_text(code="AP-POL", version_no=2, body_text=body)
    assert len(chunks) == 3
    assert chunks[0].section_heading == "Approval Limits"
    assert chunks[0].citation_ref == "AP-POL v2 §1 (Approval Limits)"
    assert chunks[2].section_heading == "Vendor Bank Changes"
    assert chunks[2].citation_ref == "AP-POL v2 §3 (Vendor Bank Changes)"

    for idx, ch in enumerate(chunks, start=1):
        assert ch.chunk_no == idx
        assert body[ch.char_start : ch.char_end] == ch.content


def test_long_paragraph_splits_cleanly_within_max_chars() -> None:
    long_para = " ".join(["approval"] * 40)
    chunks = chunk_policy_text(code="AP-LONG", version_no=1, body_text=long_para, max_chars=80)
    assert len(chunks) > 1
    for ch in chunks:
        assert len(ch.content) <= 80
        assert long_para[ch.char_start : ch.char_end] == ch.content


def test_empty_body_returns_no_chunks_and_tiny_max_chars_raises() -> None:
    assert chunk_policy_text(code="AP", version_no=1, body_text="   \n") == []
    with pytest.raises(ValueError):
        chunk_policy_text(code="AP", version_no=1, body_text="hello", max_chars=10)
