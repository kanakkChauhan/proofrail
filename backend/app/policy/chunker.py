"""Deterministic policy document section chunker with exact character offsets."""

import re
from dataclasses import dataclass

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
DEFAULT_MAX_CHUNK_CHARS = 800


@dataclass(frozen=True)
class PolicyChunkDraft:
    """One deterministic chunk ready to persist into policy_chunks."""

    chunk_no: int
    section_heading: str
    citation_ref: str
    content: str
    char_start: int
    char_end: int


def _split_long_block(text: str, base_offset: int, max_chars: int) -> list[tuple[str, int, int]]:
    """Split an oversized block along whitespace without losing character offsets."""
    results: list[tuple[str, int, int]] = []
    pos = 0
    length = len(text)
    while pos < length:
        while pos < length and text[pos].isspace():
            pos += 1
        if pos >= length:
            break
        end = min(pos + max_chars, length)
        if end < length:
            split_at = text.rfind(" ", pos, end)
            if split_at > pos:
                end = split_at
        piece = text[pos:end].strip()
        if piece:
            rel_start = text.find(piece, pos, end)
            results.append((piece, base_offset + rel_start, base_offset + rel_start + len(piece)))
        pos = end
    return results


def chunk_policy_text(
    *,
    code: str,
    version_no: int,
    body_text: str,
    max_chars: int = DEFAULT_MAX_CHUNK_CHARS,
) -> list[PolicyChunkDraft]:
    """Split policy text into headed, offset-anchored chunks with stable citation refs."""
    if max_chars < 50:
        raise ValueError("max_chars must be at least 50")
    if not body_text.strip():
        return []

    sections: list[tuple[str, int, int]] = []
    current_heading = "General"
    sec_start = 0
    cursor = 0

    for line in body_text.splitlines(keepends=True):
        m = _HEADING_RE.match(line.strip())
        if m:
            if cursor > sec_start and body_text[sec_start:cursor].strip():
                sections.append((current_heading, sec_start, cursor))
            current_heading = m.group(2).strip()
            sec_start = cursor + len(line)
        cursor += len(line)
    if cursor > sec_start and body_text[sec_start:cursor].strip():
        sections.append((current_heading, sec_start, cursor))

    drafts: list[PolicyChunkDraft] = []
    chunk_no = 0
    for heading, s_start, s_end in sections:
        sec_text = body_text[s_start:s_end]
        for para_match in re.finditer(r"(?:[^\n]|\n(?!\s*\n))+", sec_text):
            raw_para = para_match.group(0)
            stripped = raw_para.strip()
            if not stripped:
                continue
            lead_ws = raw_para.find(stripped)
            para_offset = s_start + para_match.start() + lead_ws
            if len(stripped) <= max_chars:
                pieces = [(stripped, para_offset, para_offset + len(stripped))]
            else:
                pieces = _split_long_block(stripped, para_offset, max_chars)
            for piece, c_start, c_end in pieces:
                chunk_no += 1
                citation_ref = f"{code} v{version_no} §{chunk_no} ({heading})"
                drafts.append(
                    PolicyChunkDraft(
                        chunk_no=chunk_no,
                        section_heading=heading,
                        citation_ref=citation_ref,
                        content=piece,
                        char_start=c_start,
                        char_end=c_end,
                    )
                )
    return drafts
