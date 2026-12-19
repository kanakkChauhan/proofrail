"""Anchor extracted text to word boxes on document pages (pure, no I/O).

Anchoring turns a transcription into evidence: a value is trusted only as far as it can
be found in the page text and tied to a box.
"""

import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from app.domain.errors import ValidationError

AnchorStatus = Literal["anchored", "ambiguous", "unanchored"]
AnchorKind = Literal["exact", "contained"]
Box = tuple[float, float, float, float]

MIN_CONTAINED_LENGTH = 3
MAX_ANCHOR_TOKENS = 30


@dataclass(frozen=True)
class WordRef:
    """A word with its pixel box (x0, y0, x1, y1), origin top-left."""

    text: str
    box: Box


@dataclass(frozen=True)
class PageWords:
    """All words of one page in reading order."""

    page_no: int
    words: tuple[WordRef, ...]


@dataclass(frozen=True)
class IndexedPage:
    """A page with its words pre-normalised for matching."""

    page_no: int
    words: tuple[WordRef, ...]
    normalised: tuple[str, ...]


@dataclass(frozen=True)
class Anchor:
    """Where a value was found. `box` and `page_no` are those of the first match."""

    status: AnchorStatus
    kind: AnchorKind | None
    page_no: int | None
    box: Box | None
    match_count: int


UNANCHORED = Anchor("unanchored", None, None, None, 0)


def _norm(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold().strip()


def _bad_words() -> ValidationError:
    return ValidationError("Stored words are malformed.", details={"reason": "bad_words"})


def words_from_json(page_no: int, raw: object) -> PageWords:
    """Convert stored text_words JSON ([{text, box:[x0,y0,x1,y1]}]); None means no words."""
    if raw is None:
        return PageWords(page_no, ())
    if not isinstance(raw, list):
        raise _bad_words()
    words: list[WordRef] = []
    for item in raw:
        if not isinstance(item, dict):
            raise _bad_words()
        text = item.get("text")
        box = item.get("box")
        if not isinstance(text, str) or not isinstance(box, list) or len(box) != 4:
            raise _bad_words()
        if not all(type(v) in (int, float) for v in box):
            raise _bad_words()
        words.append(WordRef(text, (float(box[0]), float(box[1]), float(box[2]), float(box[3]))))
    return PageWords(page_no, tuple(words))


def build_index(pages: Sequence[PageWords]) -> tuple[IndexedPage, ...]:
    """Pre-normalise every page once so many fields can be anchored cheaply."""
    return tuple(
        IndexedPage(p.page_no, p.words, tuple(_norm(w.text) for w in p.words)) for p in pages
    )


def _union(boxes: Sequence[Box]) -> Box:
    return (
        min(b[0] for b in boxes),
        min(b[1] for b in boxes),
        max(b[2] for b in boxes),
        max(b[3] for b in boxes),
    )


def anchor_text(raw: str, index: Sequence[IndexedPage]) -> Anchor:
    """Find `raw` in the pages.

    An exact consecutive-word match wins; otherwise a single-token value may be contained
    inside a longer word. Comparison is Unicode-normalised and case-insensitive.
    """
    tokens = tuple(t for t in (_norm(part) for part in raw.split()) if t)
    if not tokens or len(tokens) > MAX_ANCHOR_TOKENS:
        return UNANCHORED
    size = len(tokens)
    matches: list[tuple[int, Box]] = []
    for page in index:
        for start in range(max(len(page.normalised) - size + 1, 0)):
            if page.normalised[start] != tokens[0]:
                continue
            if page.normalised[start : start + size] == tokens:
                boxes = [w.box for w in page.words[start : start + size]]
                matches.append((page.page_no, _union(boxes)))
    kind: AnchorKind = "exact"
    if not matches and size == 1 and len(tokens[0]) >= MIN_CONTAINED_LENGTH:
        kind = "contained"
        for page in index:
            for position, word in enumerate(page.normalised):
                if tokens[0] in word:
                    matches.append((page.page_no, page.words[position].box))
    if not matches:
        return UNANCHORED
    page_no, box = matches[0]
    status: AnchorStatus = "anchored" if len(matches) == 1 else "ambiguous"
    return Anchor(status, kind, page_no, box, len(matches))
