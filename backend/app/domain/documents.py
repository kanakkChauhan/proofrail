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
            details={
                "reason": "too_many_pages",
                "max_pages": max_pages,
                "page_count": page_count,
            },
        )


def render_size_px(width_pt: float, height_pt: float, dpi: int) -> tuple[int, int]:
    """Rendered size in pixels for a page of the given size in points."""
    finite = math.isfinite(width_pt) and math.isfinite(height_pt)
    if not finite or width_pt <= 0 or height_pt <= 0:
        raise ValidationError("Page size is invalid.", details={"reason": "bad_page_size"})
    scale = dpi / POINTS_PER_INCH
    return math.ceil(width_pt * scale), math.ceil(height_pt * scale)


def check_page_pixels(width_px: int, height_px: int, max_pixels: int) -> None:
    """Reject pages whose rendered pixel count exceeds the limit (inclusive boundary)."""
    if width_px * height_px > max_pixels:
        raise ValidationError(
            "Page is too large to render safely.",
            details={"reason": "page_too_large", "max_pixels": max_pixels},
        )


def _union_box(
    box: tuple[float, float, float, float] | None,
    c: CharBox,
) -> tuple[float, float, float, float]:
    if box is None:
        return (c.left, c.bottom, c.right, c.top)
    return (
        min(box[0], c.left),
        min(box[1], c.bottom),
        max(box[2], c.right),
        max(box[3], c.top),
    )


def _emit_word(
    words: list[WordBox],
    text: list[str],
    box: tuple[float, float, float, float] | None,
) -> None:
    if text and box is not None:
        words.append(WordBox("".join(text), box[0], box[1], box[2], box[3]))


def group_words(chars: Sequence[CharBox]) -> list[WordBox]:
    """Group characters into words split on whitespace; the box is the union of char boxes.

    Characters with a degenerate box (zero or negative area) keep their place in the word's
    text but do not contribute to its box; a word with no usable box is dropped, because a
    wrong evidence box is worse than none.
    """
    words: list[WordBox] = []
    text: list[str] = []
    box: tuple[float, float, float, float] | None = None
    for c in chars:
        if c.char.strip() == "":
            _emit_word(words, text, box)
            text, box = [], None
            continue
        text.append(c.char)
        if c.right > c.left and c.top > c.bottom:
            box = _union_box(box, c)
    _emit_word(words, text, box)
    return words


def to_pixel_word(
    word: WordBox,
    *,
    page_height_pt: float,
    dpi: int,
    page_left_pt: float = 0.0,
) -> PixelWord:
    """Convert a point-space word box to a pixel box: scale by dpi/72 and flip the y-axis.

    `page_height_pt` is the y coordinate of the page's top edge in point space (the page
    height when the lower-left corner is the origin); `page_left_pt` is the x coordinate of
    its left edge.
    """
    scale = dpi / POINTS_PER_INCH
    return PixelWord(
        text=word.text,
        x0=round((word.left - page_left_pt) * scale, 2),
        y0=round((page_height_pt - word.top) * scale, 2),
        x1=round((word.right - page_left_pt) * scale, 2),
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


INGEST_JOB_KIND = "document.ingest"
EXTRACT_JOB_KIND = "document.extract"
UPLOAD_DOC_TYPES = frozenset({"invoice", "po", "grn", "policy_source", "other"})
_KIND_BY_MIME: dict[str, DocumentKind] = {mime: kind for kind, mime in MIME_BY_KIND.items()}


def check_doc_type(doc_type: str) -> None:
    """Reject document types that cannot be uploaded through the file endpoint."""
    if doc_type not in UPLOAD_DOC_TYPES:
        raise ValidationError(
            "Unsupported document type.",
            details={"reason": "bad_doc_type", "allowed": sorted(UPLOAD_DOC_TYPES)},
        )


def kind_for_mime(mime: str) -> DocumentKind:
    """Map a stored MIME type back to a document kind."""
    kind = _KIND_BY_MIME.get(mime)
    if kind is None:
        raise ValidationError("Unsupported stored file type.", details={"reason": "bad_mime"})
    return kind


def build_page_key(org_id: UUID, version_id: UUID, page_no: int) -> str:
    """Object-store key for a rendered page image of a document version."""
    if page_no < 1:
        raise ValidationError("Invalid page number.", details={"reason": "bad_page_no"})
    return f"orgs/{org_id}/pages/{version_id}/{page_no:03d}.png"
