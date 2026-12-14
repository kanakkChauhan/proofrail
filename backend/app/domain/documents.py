"""Pure upload validation and PDF geometry rules (no I/O, no framework imports)."""

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from app.domain.errors import (
    PayloadTooLargeError,
    UnsupportedMediaTypeError,
    ValidationError,
)

DocumentKind = Literal["pdf", "png", "jpeg"]

MIME_BY_KIND: dict[DocumentKind, str] = {
    "pdf": "application/pdf",
    "png": "image/png",
    "jpeg": "image/jpeg",
}

PDF_MAGIC = b"%PDF-"
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
JPEG_MAGIC = b"\xff\xd8\xff"

POINTS_PER_INCH = 72


@dataclass(frozen=True)
class CharBox:
    """One character with its box in PDF points (origin bottom-left)."""

    char: str
    left: float
    bottom: float
    right: float
    top: float


@dataclass(frozen=True)
class WordBox:
    """A word with its bounding box in PDF points (origin bottom-left)."""

    text: str
    left: float
    bottom: float
    right: float
    top: float


@dataclass(frozen=True)
class PixelWord:
    """A word with its bounding box in rendered pixels (origin top-left)."""

    text: str
    x0: float
    y0: float
    x1: float
    y1: float


def detect_kind(head: bytes) -> DocumentKind | None:
    """Identify the file type from its leading bytes only; the file name is never trusted.

    The signature must sit at offset 0, which is stricter than some PDF readers.
    """
    if head.startswith(PDF_MAGIC):
        return "pdf"
    if head.startswith(PNG_MAGIC):
        return "png"
    if head.startswith(JPEG_MAGIC):
        return "jpeg"
    return None


def validate_upload(
    size_bytes: int,
    head: bytes,
    *,
    max_bytes: int,
    allowed_mimes: Sequence[str],
) -> DocumentKind:
    """Check size and magic bytes; return the detected kind or raise a domain error."""
    if size_bytes <= 0:
        raise ValidationError("Uploaded file is empty.", details={"reason": "empty"})
    if size_bytes > max_bytes:
        raise PayloadTooLargeError(
            "File exceeds the size limit.",
            details={"max_bytes": max_bytes},
        )
    kind = detect_kind(head)
    if kind is None or MIME_BY_KIND[kind] not in allowed_mimes:
        raise UnsupportedMediaTypeError(
            "File type is not supported.",
            details={"allowed": sorted(allowed_mimes)},
        )
    return kind


def check_page_count(page_count: int, max_pages: int) -> None:
    """Reject documents with no pages or more pages than the limit."""
    if page_count < 1:
        raise ValidationError("Document has no pages.", details={"reason": "no_pages"})
    if page_count > max_pages:
        raise ValidationError(
            "Document has too many pages.",
            details={"max_pages": max_pages, "page_count": page_count},
        )


def render_size_px(width_pt: float, height_pt: float, dpi: int) -> tuple[int, int]:
    """Rendered size in pixels for a page of the given size in points."""
    scale = dpi / POINTS_PER_INCH
    return math.ceil(width_pt * scale), math.ceil(height_pt * scale)


def check_page_pixels(width_px: int, height_px: int, max_pixels: int) -> None:
    """Reject pages whose rendered pixel count exceeds the limit (inclusive boundary)."""
    if width_px * height_px > max_pixels:
        raise ValidationError(
            "Page is too large to render safely.",
            details={"max_pixels": max_pixels},
        )


def group_words(chars: Sequence[CharBox]) -> list[WordBox]:
    """Group characters into words, splitting on whitespace; a word's box is the union."""
    words: list[WordBox] = []
    current: list[str] = []
    left = bottom = right = top = 0.0
    for c in chars:
        if c.char.strip() == "":
            if current:
                words.append(WordBox("".join(current), left, bottom, right, top))
                current = []
            continue
        if not current:
            left, bottom, right, top = c.left, c.bottom, c.right, c.top
        else:
            left = min(left, c.left)
            bottom = min(bottom, c.bottom)
            right = max(right, c.right)
            top = max(top, c.top)
        current.append(c.char)
    if current:
        words.append(WordBox("".join(current), left, bottom, right, top))
    return words


def to_pixel_word(word: WordBox, *, page_height_pt: float, dpi: int) -> PixelWord:
    """Convert a point-space word box to a pixel box: scale by dpi/72 and flip the y-axis."""
    scale = dpi / POINTS_PER_INCH
    return PixelWord(
        text=word.text,
        x0=round(word.left * scale, 2),
        y0=round((page_height_pt - word.top) * scale, 2),
        x1=round(word.right * scale, 2),
        y1=round((page_height_pt - word.bottom) * scale, 2),
    )


_SHA256_HEX_CHARS = frozenset("0123456789abcdef")


def build_raw_key(template: str, org_id: UUID, sha256_hex: str) -> str:
    """Object-store key for an original upload, content-addressed by SHA-256.

    Invariant: only a 64-character lowercase hex digest is accepted, so the key can
    never contain path separators or traversal segments.
    """
    if len(sha256_hex) != 64 or not set(sha256_hex) <= _SHA256_HEX_CHARS:
        raise ValidationError("Invalid content digest.", details={"reason": "bad_sha256"})
    return template.format(org_id=org_id, sha256=sha256_hex)
