"""Rasterise sandbox: valid files, a malformed corpus, and hostile child output."""

import json
import struct
import zlib
from collections.abc import Callable
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from app.domain.documents import DocumentKind
from app.domain.errors import ValidationError
from app.sandbox.limits import SandboxLimits
from app.sandbox.protocol import (
    MANIFEST_NAME,
    MAX_WORD_LENGTH,
    MAX_WORDS_PER_PAGE,
    PAGE_NAME_FORMAT,
)
from app.sandbox.rasterise import RasterResult, SandboxCrashError, _read_result, rasterise

LIMITS = SandboxLimits(
    wall_seconds=60,
    cpu_seconds=30,
    memory_mb=2048,
    max_pages=30,
    max_pixels=25_000_000,
    dpi=150,
)


def build_pdf(
    page_count: int = 1,
    lines: tuple[str, ...] = ("Invoice No: INV-2026-001", "Total INR 1,23,456.00"),
    mediabox: tuple[float, float, float, float] = (0.0, 0.0, 595.0, 842.0),
) -> bytes:
    """Hand-build a PDF with Helvetica text; an empty `lines` gives blank pages."""
    left, bottom, right, top = mediabox
    ops = ["BT /F1 12 Tf", f"1 0 0 1 {left + 72} {bottom + 760} Tm"]
    for i, line in enumerate(lines):
        if i:
            ops.append("0 -20 Td")
        ops.append(f"({line}) Tj")
    ops.append("ET")
    stream = "\n".join(ops).encode("latin-1") if lines else b""
    kids = " ".join(f"{4 + 2 * i} 0 R" for i in range(page_count))
    objects: list[bytes] = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{kids}] /Count {page_count} >>".encode(),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    for i in range(page_count):
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [{left} {bottom} {right} {top}] "
            f"/Contents {5 + 2 * i} 0 R /Resources << /Font << /F1 3 0 R >> >> >>".encode()
        )
        objects.append(f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"\nendstream")
    out = b"%PDF-1.4\n"
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref_at = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode() + b"0000000000 65535 f \n"
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_at}\n%%EOF\n"
    ).encode()
    return out


def png_bytes(size: tuple[int, int] = (300, 200)) -> bytes:
    buffer = BytesIO()
    Image.new("RGBA", size, (200, 30, 30, 128)).save(buffer, format="PNG")
    return buffer.getvalue()


def jpeg_bytes(size: tuple[int, int] = (120, 80)) -> bytes:
    buffer = BytesIO()
    Image.new("RGB", size, (10, 120, 200)).save(buffer, format="JPEG")
    return buffer.getvalue()


def _chunk(tag: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(tag + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)


def png_with_declared_size(width: int, height: int) -> bytes:
    """A tiny PNG whose header claims a huge image (a decompression bomb)."""
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", header)
        + _chunk(b"IDAT", zlib.compress(b"\x00"))
        + _chunk(b"IEND", b"")
    )


async def _run(data: bytes, kind: DocumentKind = "pdf", **overrides: Any) -> RasterResult:
    async with rasterise(data, kind, replace(LIMITS, **overrides)) as result:
        return result


async def test_valid_pdf_yields_pages_png_files_and_word_boxes() -> None:
    async with rasterise(build_pdf(page_count=2), "pdf", LIMITS) as result:
        assert len(result.pages) == 2
        first = result.pages[0]
        assert (first.width_px, first.height_px) == (1240, 1755)
        assert first.has_text is True
        assert first.rotation == 0
        with Image.open(first.image_path) as image:
            assert image.size == (1240, 1755)
            assert image.mode == "RGB"
        words = {w.text: w for w in first.words}
        assert {"Invoice", "No:", "INV-2026-001", "1,23,456.00"} <= set(words)
        assert 140 < words["Invoice"].x0 < 165
        assert 140 < words["Invoice"].y0 < 165
        assert "cpu" in result.limits_applied


async def test_page_origin_offset_does_not_move_word_boxes() -> None:
    plain = await _run(build_pdf())
    shifted = await _run(build_pdf(mediabox=(50.0, 30.0, 645.0, 872.0)))
    a = {w.text: w for w in plain.pages[0].words}
    b = {w.text: w for w in shifted.pages[0].words}
    assert a.keys() == b.keys()
    for text, word in a.items():
        other = b[text]
        assert abs(word.x0 - other.x0) < 0.1
        assert abs(word.y0 - other.y0) < 0.1
        assert abs(word.x1 - other.x1) < 0.1
        assert abs(word.y1 - other.y1) < 0.1


async def test_blank_page_has_no_text_layer() -> None:
    result = await _run(build_pdf(lines=()))
    assert result.pages[0].has_text is False
    assert result.pages[0].words == []


async def test_page_limit_boundaries() -> None:
    ok = await _run(build_pdf(page_count=30), dpi=36)
    assert len(ok.pages) == 30
    with pytest.raises(ValidationError) as excinfo:
        await _run(build_pdf(page_count=31), dpi=36)
    assert excinfo.value.details["reason"] == "too_many_pages"


async def test_oversized_page_is_rejected_before_rendering() -> None:
    with pytest.raises(ValidationError) as excinfo:
        await _run(build_pdf(mediabox=(0.0, 0.0, 7000.0, 7000.0)))
    assert excinfo.value.details["reason"] == "page_too_large"


async def test_large_but_allowed_page_renders_within_the_limits() -> None:
    result = await _run(build_pdf(mediabox=(0.0, 0.0, 2000.0, 2000.0)))
    assert (result.pages[0].width_px, result.pages[0].height_px) == (4167, 4167)


VALID_PDF = build_pdf()
CORRUPT_PDFS = {
    "empty": b"",
    "header-only": b"%PDF-1.7\n",
    "garbage-after-header": b"%PDF-1.7\n" + bytes(range(256)) * 8,
    "png-bytes-as-pdf": png_bytes(),
    "plain-text": b"this is not a pdf at all\n" * 40,
}


@pytest.mark.parametrize("data", list(CORRUPT_PDFS.values()), ids=list(CORRUPT_PDFS))
async def test_corrupt_pdfs_are_rejected_cleanly(data: bytes) -> None:
    with pytest.raises(ValidationError) as excinfo:
        await _run(data)
    assert excinfo.value.details["reason"] in {"unreadable", "no_pages"}


async def test_truncated_pdf_is_rejected_or_recovered_but_never_crashes() -> None:
    try:
        result = await _run(VALID_PDF[: len(VALID_PDF) // 2])
    except ValidationError as exc:
        assert exc.details["reason"] in {"unreadable", "no_pages"}
    else:
        assert result.pages


async def test_png_is_converted_to_a_clean_single_page() -> None:
    async with rasterise(png_bytes(), "png", LIMITS) as result:
        assert len(result.pages) == 1
        page = result.pages[0]
        assert (page.width_px, page.height_px) == (300, 200)
        assert page.has_text is False
        assert page.words == []
        with Image.open(page.image_path) as image:
            assert image.mode == "RGB"
            assert image.info.get("exif") is None


async def test_jpeg_is_converted_to_a_clean_single_page() -> None:
    result = await _run(jpeg_bytes(), "jpeg")
    assert (result.pages[0].width_px, result.pages[0].height_px) == (120, 80)


async def test_declared_huge_png_is_rejected_before_decoding() -> None:
    with pytest.raises(ValidationError) as excinfo:
        await _run(png_with_declared_size(40000, 40000), "png")
    assert excinfo.value.details["reason"] == "page_too_large"


@pytest.mark.parametrize(
    ("data", "kind"),
    [
        (b"\x89PNG\r\n\x1a\n" + b"junk" * 50, "png"),
        (b"\xff\xd8\xff\xe0" + b"junk" * 50, "jpeg"),
        (png_bytes(), "jpeg"),
        (jpeg_bytes(), "png"),
    ],
    ids=["png-junk", "jpeg-junk", "png-as-jpeg", "jpeg-as-png"],
)
async def test_corrupt_or_mislabelled_images_are_rejected(data: bytes, kind: DocumentKind) -> None:
    with pytest.raises(ValidationError) as excinfo:
        await _run(data, kind)
    assert excinfo.value.details["reason"] == "unreadable"


def _valid_manifest(work: Path) -> dict[str, Any]:
    Image.new("RGB", (10, 20), "white").save(work / PAGE_NAME_FORMAT.format(1))
    return {
        "limits_applied": ["cpu"],
        "page_count": 1,
        "pages": [
            {
                "page_no": 1,
                "width_px": 10,
                "height_px": 20,
                "has_text": False,
                "rotation": 0,
                "words": [],
            }
        ],
    }


def _save(work: Path, manifest: Any) -> None:
    (work / MANIFEST_NAME).write_text(json.dumps(manifest), encoding="utf-8")


def _page(manifest: dict[str, Any]) -> dict[str, Any]:
    page: dict[str, Any] = manifest["pages"][0]
    return page


def test_a_valid_manifest_is_accepted(tmp_path: Path) -> None:
    _save(tmp_path, _valid_manifest(tmp_path))
    result = _read_result(tmp_path, LIMITS)
    assert len(result.pages) == 1
    assert (result.pages[0].width_px, result.pages[0].height_px) == (10, 20)


def _tamper_count(m: dict[str, Any], work: Path) -> None:
    m["page_count"] = 2


def _tamper_zero_pages(m: dict[str, Any], work: Path) -> None:
    m["page_count"] = 0
    m["pages"] = []


def _tamper_width(m: dict[str, Any], work: Path) -> None:
    _page(m)["width_px"] = 11


def _tamper_huge_dimensions(m: dict[str, Any], work: Path) -> None:
    _page(m)["width_px"] = _page(m)["height_px"] = 100_000


def _tamper_rotation(m: dict[str, Any], work: Path) -> None:
    _page(m)["rotation"] = 45


def _tamper_has_text(m: dict[str, Any], work: Path) -> None:
    _page(m)["has_text"] = "yes"


def _tamper_page_no(m: dict[str, Any], work: Path) -> None:
    _page(m)["page_no"] = 2


def _tamper_pages_not_list(m: dict[str, Any], work: Path) -> None:
    m["pages"] = {"1": "x"}


def _tamper_too_many_words(m: dict[str, Any], work: Path) -> None:
    _page(m)["words"] = [["w", 0, 0, 1, 1]] * (MAX_WORDS_PER_PAGE + 1)


def _tamper_long_word(m: dict[str, Any], work: Path) -> None:
    _page(m)["words"] = [["w" * (MAX_WORD_LENGTH + 1), 0, 0, 1, 1]]


def _tamper_bad_word_shape(m: dict[str, Any], work: Path) -> None:
    _page(m)["words"] = [["w", 0, 0, "x", 1]]


def _tamper_unknown_limit(m: dict[str, Any], work: Path) -> None:
    m["limits_applied"] = ["root_access"]


def _tamper_float_dimension(m: dict[str, Any], work: Path) -> None:
    _page(m)["width_px"] = 10.0


def _tamper_missing_png(m: dict[str, Any], work: Path) -> None:
    (work / PAGE_NAME_FORMAT.format(1)).unlink()


def _tamper_symlinked_png(m: dict[str, Any], work: Path) -> None:
    target = work / "elsewhere.png"
    (work / PAGE_NAME_FORMAT.format(1)).rename(target)
    (work / PAGE_NAME_FORMAT.format(1)).symlink_to(target)


def _tamper_not_a_png(m: dict[str, Any], work: Path) -> None:
    (work / PAGE_NAME_FORMAT.format(1)).write_bytes(b"x" * 64)


TAMPERS: dict[str, Callable[[dict[str, Any], Path], None]] = {
    "count-mismatch": _tamper_count,
    "zero-pages": _tamper_zero_pages,
    "width-mismatch": _tamper_width,
    "huge-dimensions": _tamper_huge_dimensions,
    "bad-rotation": _tamper_rotation,
    "has-text-not-bool": _tamper_has_text,
    "wrong-page-number": _tamper_page_no,
    "pages-not-a-list": _tamper_pages_not_list,
    "too-many-words": _tamper_too_many_words,
    "word-too-long": _tamper_long_word,
    "bad-word-shape": _tamper_bad_word_shape,
    "unknown-limit-name": _tamper_unknown_limit,
    "float-dimension": _tamper_float_dimension,
    "missing-png": _tamper_missing_png,
    "symlinked-png": _tamper_symlinked_png,
    "not-a-png": _tamper_not_a_png,
}


@pytest.mark.parametrize("name", list(TAMPERS))
def test_tampered_manifests_are_rejected(tmp_path: Path, name: str) -> None:
    manifest = _valid_manifest(tmp_path)
    TAMPERS[name](manifest, tmp_path)
    _save(tmp_path, manifest)
    with pytest.raises(SandboxCrashError):
        _read_result(tmp_path, LIMITS)


def test_missing_or_non_object_manifest_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(SandboxCrashError):
        _read_result(tmp_path, LIMITS)
    _save(tmp_path, [1, 2, 3])
    with pytest.raises(SandboxCrashError):
        _read_result(tmp_path, LIMITS)
