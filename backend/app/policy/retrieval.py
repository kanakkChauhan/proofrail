"""Hybrid PostgreSQL FTS + pg_trgm policy chunk retriever with citations (no paid embeddings)."""

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

DEFAULT_MIN_SIMILARITY = 0.12
SNIPPET_MAX_CHARS = 280


@dataclass(frozen=True)
class PolicyCitation:
    """A retrieved policy chunk with its document metadata and relevance score."""

    chunk_id: UUID
    policy_document_id: UUID
    code: str
    title: str
    version_no: int
    chunk_no: int
    section_heading: str
    citation_ref: str
    snippet: str
    score: float
    rules_json: dict[str, Any]


_RETRIEVE_SQL = text(
    """
    WITH q AS (
        SELECT websearch_to_tsquery('english', CAST(:query AS text)) AS tsq
    )
    SELECT
        c.id AS chunk_id,
        d.id AS policy_document_id,
        d.code AS code,
        d.title AS title,
        d.version_no AS version_no,
        c.chunk_no AS chunk_no,
        c.section_heading AS section_heading,
        c.citation_ref AS citation_ref,
        c.content AS content,
        d.rules_json AS rules_json,
        (
            0.65 * COALESCE(ts_rank_cd(c.content_tsv, q.tsq), 0.0)
            + 0.35 * GREATEST(
                similarity(c.content, CAST(:query AS text)),
                word_similarity(CAST(:query AS text), c.content)
            )
        ) AS score
    FROM public.policy_chunks AS c
    JOIN public.policy_documents AS d
      ON d.id = c.policy_document_id
    CROSS JOIN q
    WHERE d.status = 'active'
      AND (
          c.content_tsv @@ q.tsq
          OR similarity(c.content, CAST(:query AS text)) >= CAST(:min_sim AS real)
          OR word_similarity(CAST(:query AS text), c.content) >= CAST(:min_sim AS real)
      )
    ORDER BY score DESC, d.code ASC, c.chunk_no ASC
    LIMIT CAST(:limit AS integer)
    """
)


def _make_snippet(content: str) -> str:
    compact = " ".join(content.split())
    if len(compact) <= SNIPPET_MAX_CHARS:
        return compact
    return compact[: SNIPPET_MAX_CHARS - 3].rstrip() + "..."


async def retrieve_policy_chunks(
    session: AsyncSession,
    *,
    query: str,
    limit: int = 5,
    min_similarity: float = DEFAULT_MIN_SIMILARITY,
) -> list[PolicyCitation]:
    """Retrieve ranked active policy chunks using Postgres FTS + pg_trgm under tenant RLS."""
    cleaned = query.strip()
    if not cleaned:
        return []
    rows = (
        await session.execute(
            _RETRIEVE_SQL,
            {"query": cleaned, "min_sim": min_similarity, "limit": limit},
        )
    ).all()
    return [
        PolicyCitation(
            chunk_id=row.chunk_id,
            policy_document_id=row.policy_document_id,
            code=row.code,
            title=row.title,
            version_no=int(row.version_no),
            chunk_no=int(row.chunk_no),
            section_heading=row.section_heading,
            citation_ref=row.citation_ref,
            snippet=_make_snippet(row.content),
            score=float(row.score),
            rules_json=dict(row.rules_json) if row.rules_json else {},
        )
        for row in rows
    ]
