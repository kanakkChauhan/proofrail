"""Evidence and claims: every extracted value is tied to where it was read.

evidence rows are append-only and say which document page and box a value came from
(or that it could not be anchored). claims point at their evidence, so a claim without
evidence cannot exist. When evidence is superseded, claims written before the new
evidence epoch are invalidated and anything built on them must be re-derived.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy import text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession

_STATUSES = frozenset({"anchored", "ambiguous", "unanchored"})


@dataclass(frozen=True)
class EvidenceDraft:
    """One value and the place it was read from."""

    field: str
    line_no: int | None
    raw_text: str
    anchor_status: str
    page_no: int | None
    box: tuple[float, float, float, float] | None


def _positive_int(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return None
    return value


def _box(value: object) -> tuple[float, float, float, float] | None:
    if not isinstance(value, list | tuple) or len(value) != 4:
        return None
    numbers: list[float] = []
    for item in value:
        if isinstance(item, bool) or not isinstance(item, int | float):
            return None
        numbers.append(float(item))
    return (numbers[0], numbers[1], numbers[2], numbers[3])


def evidence_drafts(result: object) -> list[EvidenceDraft]:
    """Turn an extraction run's stored result into evidence rows, trusting nothing."""
    fields = result.get("fields") if isinstance(result, Mapping) else None
    if not isinstance(fields, list):
        return []
    drafts: list[EvidenceDraft] = []
    for item in fields:
        if not isinstance(item, Mapping):
            continue
        name, raw = item.get("field"), item.get("raw")
        if not isinstance(name, str) or not name or not isinstance(raw, str) or not raw:
            continue
        status = item.get("status")
        status = status if isinstance(status, str) and status in _STATUSES else "unanchored"
        page, box = _positive_int(item.get("page_no")), _box(item.get("box"))
        if status == "anchored" and (page is None or box is None):
            status = "unanchored"
        if status == "unanchored":
            page, box = None, None
        drafts.append(
            EvidenceDraft(name, _positive_int(item.get("line_no")), raw, status, page, box)
        )
    return drafts


_FIND_RUN = text(
    """
    SELECT i.id AS invoice_id, i.evidence_epoch AS epoch, r.id AS run_id, r.result AS result
    FROM document_versions v
    JOIN invoices i ON i.source_document_id = v.document_id
    JOIN extraction_runs r ON r.document_version_id = v.id AND r.status = 'succeeded'
    WHERE v.id = :version_id
    ORDER BY r.created_at DESC
    LIMIT 1
    """
)
_INSERT_EVIDENCE = text(
    """
    INSERT INTO evidence (org_id, invoice_id, document_version_id, extraction_run_id,
                          field, line_no, raw_text, anchor_status, page_no, box)
    VALUES (:org_id, :invoice_id, :version_id, :run_id,
            :field, :line_no, :raw_text, :anchor_status, :page_no, :box)
    ON CONFLICT (extraction_run_id, field, (COALESCE(line_no, 0))) DO NOTHING
    """
).bindparams(sa.bindparam("box", type_=JSONB(none_as_null=True)))
_INSERT_CLAIMS = text(
    """
    INSERT INTO claims (org_id, invoice_id, evidence_id, field, line_no, value_raw,
                        anchor_status, evidence_epoch)
    SELECT e.org_id, e.invoice_id, e.id, e.field, e.line_no, e.raw_text, e.anchor_status, :epoch
    FROM evidence e
    WHERE e.extraction_run_id = :run_id
      AND NOT EXISTS (SELECT 1 FROM claims c WHERE c.evidence_id = e.id)
    RETURNING id
    """
)


async def record_for_document_version(session: AsyncSession, org_id: UUID, version_id: UUID) -> int:
    """Write evidence and claims for a version's successful run. Idempotent; returns new claims."""
    row = (await session.execute(_FIND_RUN, {"version_id": version_id})).first()
    if row is None:
        return 0
    drafts = evidence_drafts(row.result)
    if not drafts:
        return 0
    await session.execute(
        _INSERT_EVIDENCE,
        [
            {
                "org_id": org_id,
                "invoice_id": row.invoice_id,
                "version_id": version_id,
                "run_id": row.run_id,
                "field": d.field,
                "line_no": d.line_no,
                "raw_text": d.raw_text,
                "anchor_status": d.anchor_status,
                "page_no": d.page_no,
                "box": list(d.box) if d.box is not None else None,
            }
            for d in drafts
        ],
    )
    claims = await session.execute(_INSERT_CLAIMS, {"epoch": row.epoch, "run_id": row.run_id})
    return len(claims.all())


async def invalidate_claims(session: AsyncSession, invoice_id: UUID, reason: str) -> int:
    """Supersede an invoice's evidence: bump its epoch and invalidate claims from before it."""
    epoch = (
        await session.execute(
            text(
                "UPDATE invoices SET evidence_epoch = evidence_epoch + 1 "
                "WHERE id = :id RETURNING evidence_epoch"
            ),
            {"id": invoice_id},
        )
    ).scalar_one_or_none()
    if epoch is None:
        return 0
    stale: Any = await session.execute(
        text(
            "UPDATE claims SET status = 'invalidated', invalidated_at = now(), "
            "invalidated_reason = :reason "
            "WHERE invoice_id = :id AND status = 'valid' AND evidence_epoch < :epoch "
            "RETURNING id"
        ),
        {"id": invoice_id, "reason": reason, "epoch": epoch},
    )
    return len(stale.all())
