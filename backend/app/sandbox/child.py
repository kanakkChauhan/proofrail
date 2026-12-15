"""Sandbox child: decode one document into page PNGs, text words and a manifest.

Run as `python -m app.sandbox.child <workdir> <kind> <dpi> <max_pages> <max_pixels>`.
Never imports application settings, the database, or the network stack. Limits are
applied before any decoding library is imported.
"""

import json
import os
import sys
from pathlib import Path
from typing import Any

from app.domain.errors import DomainError
from app.sandbox.limits import apply_limits_from_env
from app.sandbox.protocol import (
    ERROR_NAME,
    EXIT_OK,
    EXIT_REJECTED,
    EXIT_UNREADABLE,
    INPUT_NAME,
    MANIFEST_NAME,
    MAX_CHARS_PER_PAGE,
    MAX_WORD_LENGTH,
    MAX_WORDS_PER_PAGE,
    PAGE_NAME_FORMAT,
)

_UNREADABLE_BASES = (OSError, ValueError, SyntaxError, EOFError)
_UNREADABLE_NAMES = frozenset({"PdfiumError", "UnidentifiedImageError", "DecompressionBombError"})


def _is_unreadable(exc: BaseException) -> bool:
    return isinstance(exc, _UNREADABLE_BASES) or type(exc).__name__ in _UNREADABLE_NAMES


def _write_json(path: Path, data: dict[str, Any]) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    os.replace(tmp, path)


def _extract_words(
    page: Any,
    *,
    left: float,
    top: float,
    dpi: int,
    rotation: int,
) -> tuple[bool, list[list[Any]]]:
    from app.domain.documents import CharBox, group_words, to_pixel_word

    textpage = page.get_textpage()
    try:
        count = min(textpage.count_chars(), MAX_CHARS_PER_PAGE)
        chars: list[CharBox] = []
        for index in range(count):
            char = textpage.get_text_range(index, 1)
            box_left, box_bottom, box_right, box_top = textpage.get_charbox(index)
            chars.append(CharBox(char, box_left, box_bottom, box_right, box_top))
    finally:
        textpage.close()
    has_text = any(c.char.strip() for c in chars)
    if rotation != 0:
        # Boxes on rotated pages would be misplaced; no words is safer than wrong words.
        return has_text, []
    words = [
        to_pixel_word(w, page_height_pt=top, page_left_pt=left, dpi=dpi)
        for w in group_words(chars)
        if len(w.text) <= MAX_WORD_LENGTH
    ][:MAX_WORDS_PER_PAGE]
    return has_text, [[w.text, w.x0, w.y0, w.x1, w.y1] for w in words]


def _render_pdf_page(
    page: Any,
    number: int,
    work: Path,
    dpi: int,
    max_pixels: int,
) -> dict[str, Any]:
    from app.domain.documents import POINTS_PER_INCH, check_page_pixels, render_size_px

    width_pt, height_pt = page.get_size()
    width_px, height_px = render_size_px(width_pt, height_pt, dpi)
    check_page_pixels(width_px, height_px, max_pixels)

    rotation = int(page.get_rotation())
    left, _bottom, _right, top = page.get_cropbox()
    has_text, words = _extract_words(page, left=left, top=top, dpi=dpi, rotation=rotation)

    bitmap = page.render(scale=dpi / POINTS_PER_INCH)
    try:
        image = bitmap.to_pil()
    finally:
        bitmap.close()
    try:
        check_page_pixels(image.width, image.height, max_pixels)
        image = image.convert("RGB")
        image.save(work / PAGE_NAME_FORMAT.format(number), format="PNG")
        size = image.size
    finally:
        image.close()
    return {
        "page_no": number,
        "width_px": size[0],
        "height_px": size[1],
        "has_text": has_text,
        "rotation": rotation,
        "words": words,
    }


def _rasterise_pdf(work: Path, dpi: int, max_pages: int, max_pixels: int) -> list[dict[str, Any]]:
    import pypdfium2 as pdfium

    from app.domain.documents import check_page_count

    doc = pdfium.PdfDocument(str(work / INPUT_NAME))
    try:
        check_page_count(len(doc), max_pages)
        pages: list[dict[str, Any]] = []
        for index in range(len(doc)):
            page = doc[index]
            try:
                pages.append(_render_pdf_page(page, index + 1, work, dpi, max_pixels))
            finally:
                page.close()
        return pages
    finally:
        doc.close()


def _flatten_to_rgb(image: Any) -> Any:
    from PIL import Image

    has_alpha = image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info)
    if has_alpha:
        rgba = image.convert("RGBA")
        background = Image.new("RGB", rgba.size, (255, 255, 255))
        background.paste(rgba, mask=rgba.getchannel("A"))
        return background
    return image.convert("RGB")


def _rasterise_image(work: Path, kind: str, max_pixels: int) -> list[dict[str, Any]]:
    from PIL import Image, ImageOps

    from app.domain.documents import check_page_pixels

    # Pillow's own bomb check is disabled: the explicit size check below runs before
    # any pixel data is decoded.
    Image.MAX_IMAGE_PIXELS = None
    expected = {"png": {"PNG"}, "jpeg": {"JPEG", "MPO"}}[kind]
    with Image.open(work / INPUT_NAME) as opened:
        if opened.format not in expected:
            raise ValueError("file content does not match its type")
        check_page_pixels(opened.width, opened.height, max_pixels)
        opened.load()
        upright = ImageOps.exif_transpose(opened)
        rgb = _flatten_to_rgb(upright)
        rgb.save(work / PAGE_NAME_FORMAT.format(1), format="PNG")
        width, height = rgb.size
    return [
        {
            "page_no": 1,
            "width_px": width,
            "height_px": height,
            "has_text": False,
            "rotation": 0,
            "words": [],
        }
    ]


def main(argv: list[str]) -> int:
    """Entry point; returns the process exit code."""
    applied = apply_limits_from_env()
    work = Path(argv[1])
    kind = argv[2]
    dpi, max_pages, max_pixels = int(argv[3]), int(argv[4]), int(argv[5])
    try:
        if kind == "pdf":
            pages = _rasterise_pdf(work, dpi, max_pages, max_pixels)
        else:
            pages = _rasterise_image(work, kind, max_pixels)
    except DomainError as exc:
        reason = exc.details.get("reason")
        _write_json(work / ERROR_NAME, {"reason": reason if isinstance(reason, str) else "unknown"})
        return EXIT_REJECTED
    except Exception as exc:
        if _is_unreadable(exc):
            _write_json(work / ERROR_NAME, {"reason": "unreadable"})
            return EXIT_UNREADABLE
        raise
    _write_json(
        work / MANIFEST_NAME,
        {"limits_applied": applied, "page_count": len(pages), "pages": pages},
    )
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main(sys.argv))
