"""Unit tests for pure upload validation and PDF geometry rules."""

from uuid import UUID

import pytest

from app.domain.documents import (
    CharBox,
    WordBox,
    build_raw_key,
    check_page_count,
    check_page_pixels,
    detect_kind,
    group_words,
    render_size_px,
    to_pixel_word,
    validate_upload,
)
from app.domain.errors import (
    ErrorCode,
    PayloadTooLargeError,
    UnsupportedMediaTypeError,
    ValidationError,
)

ALL_MIMES = ("application/pdf", "image/png", "image/jpeg")
PNG_HEAD = b"\x89PNG\r\n\x1a\n" + b"\x00" * 8


@pytest.mark.parametrize(
    ("head", "expected"),
    [
        (b"%PDF-1.7\n%rest", "pdf"),
        (PNG_HEAD, "png"),
        (b"\xff\xd8\xff\xe0\x00\x10JFIF", "jpeg"),
        (b"", None),
        (b"GIF89a....", None),
        (b"MZ\x90\x00", None),
        (b" %PDF-1.7", None),
        (b"PK\x03\x04", None),
    ],
)
def test_detect_kind_uses_magic_bytes_at_offset_zero(head: bytes, expected: str | None) -> None:
    assert detect_kind(head) == expected


def test_validate_upload_accepts_each_allowed_kind() -> None:
    assert validate_upload(100, b"%PDF-1.4", max_bytes=1000, allowed_mimes=ALL_MIMES) == "pdf"
    assert validate_upload(100, PNG_HEAD, max_bytes=1000, allowed_mimes=ALL_MIMES) == "png"


def test_validate_upload_size_boundaries() -> None:
    head = b"%PDF-1.4"
    assert validate_upload(1000, head, max_bytes=1000, allowed_mimes=ALL_MIMES) == "pdf"
    with pytest.raises(PayloadTooLargeError) as too_large:
        validate_upload(1001, head, max_bytes=1000, allowed_mimes=ALL_MIMES)
    assert too_large.value.code == ErrorCode.PAYLOAD_TOO_LARGE
    with pytest.raises(ValidationError):
        validate_upload(0, b"", max_bytes=1000, allowed_mimes=ALL_MIMES)


def test_validate_upload_rejects_unknown_content() -> None:
    with pytest.raises(UnsupportedMediaTypeError) as bad:
        validate_upload(50, b"MZ\x90\x00 not a document", max_bytes=1000, allowed_mimes=ALL_MIMES)
    assert bad.value.code == ErrorCode.UNSUPPORTED_MEDIA_TYPE


def test_validate_upload_respects_the_allowed_mime_list() -> None:
    with pytest.raises(UnsupportedMediaTypeError):
        validate_upload(50, PNG_HEAD, max_bytes=1000, allowed_mimes=("application/pdf",))


def test_check_page_count_boundaries() -> None:
    check_page_count(1, 30)
    check_page_count(30, 30)
    with pytest.raises(ValidationError):
        check_page_count(31, 30)
    with pytest.raises(ValidationError):
        check_page_count(0, 30)


def test_render_size_matches_the_experiment_and_rounds_up() -> None:
    assert render_size_px(595.0, 842.0, 150) == (1240, 1755)
    assert render_size_px(612.0, 792.0, 72) == (612, 792)
    assert render_size_px(100.2, 100.2, 72) == (101, 101)


def test_page_pixel_limit_is_inclusive() -> None:
    check_page_pixels(5000, 5000, 25_000_000)
    with pytest.raises(ValidationError):
        check_page_pixels(5001, 5000, 25_000_000)


def _chars(text: str) -> list[CharBox]:
    return [CharBox(ch, i * 10.0, 0.0, i * 10.0 + 8.0, 10.0) for i, ch in enumerate(text)]


def test_group_words_splits_on_whitespace_and_unions_boxes() -> None:
    words = group_words(_chars("ab cd"))
    assert [w.text for w in words] == ["ab", "cd"]
    assert (words[0].left, words[0].right) == (0.0, 18.0)
    assert (words[1].left, words[1].right) == (30.0, 48.0)
    assert (words[0].bottom, words[0].top) == (0.0, 10.0)


def test_group_words_handles_runs_of_whitespace_and_edges() -> None:
    assert [w.text for w in group_words(_chars("  a   b  "))] == ["a", "b"]
    assert group_words(_chars("   \r\n ")) == []
    assert group_words([]) == []
    assert [w.text for w in group_words(_chars("1,23,456.00"))] == ["1,23,456.00"]


def test_to_pixel_word_scales_and_flips_the_y_axis() -> None:
    word = WordBox("x", left=10.0, bottom=20.0, right=30.0, top=40.0)
    one_to_one = to_pixel_word(word, page_height_pt=100.0, dpi=72)
    assert (one_to_one.x0, one_to_one.y0, one_to_one.x1, one_to_one.y1) == (10.0, 60.0, 30.0, 80.0)
    doubled = to_pixel_word(word, page_height_pt=100.0, dpi=144)
    assert (doubled.x0, doubled.y0, doubled.x1, doubled.y1) == (20.0, 120.0, 60.0, 160.0)


def test_word_at_the_top_of_the_page_has_a_small_y() -> None:
    top_word = WordBox("t", left=0.0, bottom=830.0, right=10.0, top=842.0)
    pixel = to_pixel_word(top_word, page_height_pt=842.0, dpi=150)
    assert pixel.y0 == 0.0
    assert 0.0 < pixel.y1 < 30.0


ORG = UUID("12345678-1234-5678-1234-567812345678")
TEMPLATE = "orgs/{org_id}/raw/{sha256}"


def test_build_raw_key_uses_the_template() -> None:
    digest = "ab" * 32
    assert build_raw_key(TEMPLATE, ORG, digest) == f"orgs/{ORG}/raw/{digest}"


@pytest.mark.parametrize(
    "bad",
    ["", "ab" * 31, "AB" * 32, "../" + "a" * 61, "ab/" * 21 + "a", "g" * 64],
)
def test_build_raw_key_rejects_anything_but_lowercase_sha256_hex(bad: str) -> None:
    with pytest.raises(ValidationError):
        build_raw_key(TEMPLATE, ORG, bad)


def test_degenerate_char_boxes_do_not_distort_the_word_box() -> None:
    chars = [
        CharBox("a", 10.0, 0.0, 18.0, 10.0),
        CharBox("b", 0.0, 0.0, 0.0, 0.0),
        CharBox("c", 30.0, 0.0, 38.0, 10.0),
    ]
    words = group_words(chars)
    assert [w.text for w in words] == ["abc"]
    assert (words[0].left, words[0].right) == (10.0, 38.0)


def test_word_without_any_usable_box_is_dropped() -> None:
    assert group_words([CharBox("x", 0.0, 0.0, 0.0, 0.0)]) == []


@pytest.mark.parametrize(
    ("width", "height"),
    [(0.0, 10.0), (-1.0, 10.0), (float("nan"), 10.0), (10.0, float("inf"))],
)
def test_render_size_rejects_invalid_page_sizes(width: float, height: float) -> None:
    with pytest.raises(ValidationError) as excinfo:
        render_size_px(width, height, 150)
    assert excinfo.value.details["reason"] == "bad_page_size"


def test_limit_errors_carry_machine_readable_reasons() -> None:
    with pytest.raises(ValidationError) as pages:
        check_page_count(31, 30)
    assert pages.value.details["reason"] == "too_many_pages"
    with pytest.raises(ValidationError) as pixels:
        check_page_pixels(5001, 5000, 25_000_000)
    assert pixels.value.details["reason"] == "page_too_large"


def test_to_pixel_word_applies_a_page_origin_offset() -> None:
    word = WordBox("x", left=60.0, bottom=50.0, right=80.0, top=70.0)
    shifted = to_pixel_word(word, page_height_pt=120.0, page_left_pt=50.0, dpi=72)
    assert (shifted.x0, shifted.y0, shifted.x1, shifted.y1) == (10.0, 50.0, 30.0, 70.0)
