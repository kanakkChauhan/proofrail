"""Transactional service for M11 tamper-evident AP evidence packs."""

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.audit import append_audit_event, format_audit_timestamp, verify_audit_chain
from app.domain.errors import IllegalTransitionError, NotFoundError
from app.ledger.pack import (
    PACK_VERSION,
    EvidencePackVerification,
    compute_evidence_pack_sha256,
    verify_evidence_pack,
)


@dataclass(frozen=True)
class EvidencePackRecord:
    """Summary and canonical payload for one sealed evidence pack."""

    id: UUID
    invoice_id: UUID
    evidence_epoch: int
    pack_version: str
    pack_sha256_hex: str
    audit_chain_valid: bool
    created_by: UUID | None
    created_at: datetime
    pack_json: dict[str, Any]


def _iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return format_audit_timestamp(dt)


_LOAD_INVOICE = text(
    """
    SELECT i.id, i.org_id, i.invoice_number_norm, i.fiscal_year, i.status,
           i.vendor_id, i.source_document_id, i.evidence_epoch, i.row_version,
           i.created_at,
           v.version_no, v.taxable_paise, v.cgst_paise, v.sgst_paise,
           v.igst_paise, v.grand_total_paise, v.currency, v.payee_ifsc, v.reason
    FROM public.invoices AS i
    LEFT JOIN public.invoice_versions AS v ON v.id = i.current_version_id
    WHERE i.id = :invoice_id
    LIMIT 1
    """
)

_LOAD_VENDOR = text(
    """
    SELECT id, code, legal_name, gstin, status, evidence_epoch
    FROM public.vendors
    WHERE id = :vendor_id
    LIMIT 1
    """
)

_LOAD_CLAIMS = text(
    """
    SELECT id, evidence_id, field, value_raw, anchor_status, status, evidence_epoch
    FROM public.claims
    WHERE invoice_id = :invoice_id
    ORDER BY evidence_epoch ASC, field ASC, id ASC
    """
)

_LOAD_APPROVALS = text(
    """
    SELECT id, subject_type, subject_id, evidence_epoch, required_role,
           min_approvals, policy_citation_ref, status, decided_at, consumed_at
    FROM public.approvals
    WHERE subject_type = 'invoice' AND subject_id = :invoice_id
    ORDER BY created_at ASC, id ASC
    """
)

_LOAD_DECISIONS = text(
    """
    SELECT id, approval_id, actor_type, actor_ref, decision, reason, created_at
    FROM public.approval_decisions
    WHERE invoice_id = :invoice_id
    ORDER BY created_at ASC, id ASC
    """
)

_LOAD_PAYMENTS = text(
    """
    SELECT id, amount_paise, currency, ifsc, idempotency_key, status,
           evidence_epoch, approval_id, fact_version_id, erp_reference,
           failure_reason, sent_at, confirmed_at
    FROM public.payment_instructions
    WHERE invoice_id = :invoice_id
    ORDER BY created_at ASC, id ASC
    """
)

_LOAD_PAYMENT_HISTORY = text(
    """
    SELECT h.id, h.payment_instruction_id, h.from_status, h.to_status,
           h.actor_ref, h.erp_reference, h.reason, h.created_at
    FROM public.payment_status_history AS h
    JOIN public.payment_instructions AS p ON p.id = h.payment_instruction_id
    WHERE p.invoice_id = :invoice_id
    ORDER BY h.created_at ASC, h.id ASC
    """
)

_LOAD_BANK_CHANGES = text(
    """
    SELECT id, state, requested_last4, requested_ifsc,
           verification_session_id, approval_id, applied_at
    FROM public.bank_change_requests
    WHERE vendor_id = :vendor_id
    ORDER BY created_at ASC, id ASC
    """
)

_LOAD_AUDIT_EVENTS = text(
    """
    SELECT seq, event_type, actor_ref, subject_type, subject_id,
           payload, request_id, prev_hash, row_hash, created_at
    FROM public.audit_events
    WHERE subject_type = 'invoice' AND subject_id = :invoice_id
    ORDER BY seq ASC
    """
)

_INSERT_PACK = text(
    """
    INSERT INTO public.evidence_packs (
        org_id, invoice_id, evidence_epoch, pack_version,
        pack_sha256, pack_json, audit_chain_valid, created_by
    )
    VALUES (
        :org_id, :invoice_id, :epoch, :ver,
        :sha256, CAST(:pack_json AS jsonb), :chain_ok, :uid
    )
    RETURNING id, invoice_id, evidence_epoch, pack_version,
              pack_sha256, pack_json, audit_chain_valid, created_by, created_at
    """
)

_LIST_PACKS = text(
    """
    SELECT id, invoice_id, evidence_epoch, pack_version,
           pack_sha256, pack_json, audit_chain_valid, created_by, created_at
    FROM public.evidence_packs
    WHERE (CAST(:invoice_id AS uuid) IS NULL OR invoice_id = CAST(:invoice_id AS uuid))
    ORDER BY created_at DESC, id DESC
    LIMIT CAST(:limit AS integer)
    """
)

_LOAD_PACK = text(
    """
    SELECT id, invoice_id, evidence_epoch, pack_version,
           pack_sha256, pack_json, audit_chain_valid, created_by, created_at
    FROM public.evidence_packs
    WHERE id = :pack_id
    LIMIT 1
    """
)


def _row_to_record(r: Any) -> EvidencePackRecord:
    return EvidencePackRecord(
        id=r.id,
        invoice_id=r.invoice_id,
        evidence_epoch=int(r.evidence_epoch),
        pack_version=str(r.pack_version),
        pack_sha256_hex=bytes(r.pack_sha256).hex(),
        audit_chain_valid=bool(r.audit_chain_valid),
        created_by=r.created_by,
        created_at=r.created_at,
        pack_json=dict(r.pack_json) if isinstance(r.pack_json, dict) else {},
    )


async def seal_invoice_evidence_pack(
    session: AsyncSession,
    org_id: UUID,
    invoice_id: UUID,
    *,
    actor_user_id: UUID,
    actor_ref: str,
    request_id: str,
) -> EvidencePackRecord:
    """Assemble and persist an immutable SHA-256-sealed evidence pack for an invoice."""
    inv = (await session.execute(_LOAD_INVOICE, {"invoice_id": invoice_id})).first()
    if inv is None:
        raise NotFoundError("Invoice not found.")

    chain = await verify_audit_chain(session, org_id)
    if not chain.valid:
        raise IllegalTransitionError(
            "Cannot seal evidence pack: tenant audit hash chain verification failed.",
            details={
                "reason": "audit_chain_invalid",
                "failed_seq": chain.failed_seq,
                "chain_reason": chain.reason,
            },
        )

    vendor_payload: dict[str, Any] | None = None
    bcr_payload: list[dict[str, Any]] = []
    if inv.vendor_id is not None:
        vnd = (await session.execute(_LOAD_VENDOR, {"vendor_id": inv.vendor_id})).first()
        if vnd is not None:
            vendor_payload = {
                "id": str(vnd.id),
                "code": str(vnd.code),
                "legal_name": str(vnd.legal_name),
                "gstin": vnd.gstin,
                "status": str(vnd.status),
                "evidence_epoch": int(vnd.evidence_epoch),
            }
        bcr_rows = (await session.execute(_LOAD_BANK_CHANGES, {"vendor_id": inv.vendor_id})).all()
        bcr_payload = [
            {
                "id": str(r.id),
                "state": str(r.state),
                "requested_last4": str(r.requested_last4).strip(),
                "requested_ifsc": str(r.requested_ifsc).strip(),
                "verification_session_id": (
                    str(r.verification_session_id) if r.verification_session_id else None
                ),
                "approval_id": str(r.approval_id) if r.approval_id else None,
                "applied_at": _iso(r.applied_at),
            }
            for r in bcr_rows
        ]

    claims = (await session.execute(_LOAD_CLAIMS, {"invoice_id": invoice_id})).all()
    approvals = (await session.execute(_LOAD_APPROVALS, {"invoice_id": invoice_id})).all()
    decisions = (await session.execute(_LOAD_DECISIONS, {"invoice_id": invoice_id})).all()
    payments = (await session.execute(_LOAD_PAYMENTS, {"invoice_id": invoice_id})).all()
    pay_hist = (await session.execute(_LOAD_PAYMENT_HISTORY, {"invoice_id": invoice_id})).all()
    audits = (await session.execute(_LOAD_AUDIT_EVENTS, {"invoice_id": invoice_id})).all()

    now = datetime.now(UTC)
    pack_json: dict[str, Any] = {
        "pack_version": PACK_VERSION,
        "sealed_at": _iso(now),
        "org_id": str(org_id),
        "audit_chain_valid": True,
        "audit_chain_checked_count": chain.checked_count,
        "invoice": {
            "id": str(inv.id),
            "invoice_number_norm": str(inv.invoice_number_norm),
            "fiscal_year": str(inv.fiscal_year),
            "status": str(inv.status),
            "source_document_id": str(inv.source_document_id),
            "evidence_epoch": int(inv.evidence_epoch),
            "row_version": int(inv.row_version),
            "created_at": _iso(inv.created_at),
            "version": (
                {
                    "version_no": int(inv.version_no),
                    "taxable_paise": int(inv.taxable_paise),
                    "cgst_paise": int(inv.cgst_paise),
                    "sgst_paise": int(inv.sgst_paise),
                    "igst_paise": int(inv.igst_paise),
                    "grand_total_paise": int(inv.grand_total_paise),
                    "currency": str(inv.currency).strip() if inv.currency else "INR",
                    "payee_ifsc": str(inv.payee_ifsc).strip() if inv.payee_ifsc else None,
                    "reason": str(inv.reason) if inv.reason else None,
                }
                if inv.version_no is not None
                else None
            ),
        },
        "vendor": vendor_payload,
        "claims": [
            {
                "id": str(r.id),
                "evidence_id": str(r.evidence_id),
                "field": str(r.field),
                "value_raw": str(r.value_raw),
                "anchor_status": str(r.anchor_status),
                "status": str(r.status),
                "evidence_epoch": int(r.evidence_epoch),
            }
            for r in claims
        ],
        "approvals": [
            {
                "id": str(r.id),
                "evidence_epoch": int(r.evidence_epoch),
                "required_role": str(r.required_role),
                "min_approvals": int(r.min_approvals),
                "policy_citation_ref": r.policy_citation_ref,
                "status": str(r.status),
                "decided_at": _iso(r.decided_at),
                "consumed_at": _iso(r.consumed_at),
            }
            for r in approvals
        ],
        "approval_decisions": [
            {
                "id": str(r.id),
                "approval_id": str(r.approval_id),
                "actor_type": str(r.actor_type),
                "actor_ref": str(r.actor_ref),
                "decision": str(r.decision),
                "reason": r.reason,
                "created_at": _iso(r.created_at),
            }
            for r in decisions
        ],
        "payments": [
            {
                "id": str(r.id),
                "amount_paise": int(r.amount_paise),
                "currency": str(r.currency).strip(),
                "ifsc": str(r.ifsc).strip(),
                "idempotency_key": str(r.idempotency_key),
                "status": str(r.status),
                "evidence_epoch": int(r.evidence_epoch),
                "approval_id": str(r.approval_id),
                "fact_version_id": str(r.fact_version_id),
                "erp_reference": r.erp_reference,
                "failure_reason": r.failure_reason,
                "sent_at": _iso(r.sent_at),
                "confirmed_at": _iso(r.confirmed_at),
            }
            for r in payments
        ],
        "payment_status_history": [
            {
                "id": str(r.id),
                "payment_instruction_id": str(r.payment_instruction_id),
                "from_status": r.from_status,
                "to_status": str(r.to_status),
                "actor_ref": str(r.actor_ref),
                "erp_reference": r.erp_reference,
                "reason": r.reason,
                "created_at": _iso(r.created_at),
            }
            for r in pay_hist
        ],
        "bank_changes": bcr_payload,
        "audit_events": [
            {
                "seq": int(r.seq),
                "event_type": str(r.event_type),
                "actor_ref": str(r.actor_ref),
                "subject_type": str(r.subject_type),
                "subject_id": str(r.subject_id) if r.subject_id else None,
                "payload": dict(r.payload) if isinstance(r.payload, dict) else {},
                "request_id": str(r.request_id),
                "prev_hash_hex": bytes(r.prev_hash).hex(),
                "row_hash_hex": bytes(r.row_hash).hex(),
                "created_at": _iso(r.created_at),
            }
            for r in audits
        ],
    }

    digest = compute_evidence_pack_sha256(pack_json)
    row = (
        await session.execute(
            _INSERT_PACK,
            {
                "org_id": org_id,
                "invoice_id": invoice_id,
                "epoch": int(inv.evidence_epoch),
                "ver": PACK_VERSION,
                "sha256": digest,
                "pack_json": json.dumps(pack_json, sort_keys=True, ensure_ascii=False),
                "chain_ok": True,
                "uid": actor_user_id,
            },
        )
    ).first()
    if row is None:
        raise RuntimeError("Failed to insert evidence pack.")

    await append_audit_event(
        session,
        org_id=org_id,
        event_type="ledger.evidence_pack_sealed",
        actor_ref=actor_ref,
        subject_type="invoice",
        subject_id=invoice_id,
        payload={
            "pack_id": str(row.id),
            "invoice_id": str(invoice_id),
            "evidence_epoch": int(inv.evidence_epoch),
            "pack_sha256_hex": digest.hex(),
        },
        request_id=request_id,
        created_at=now,
    )
    return _row_to_record(row)


async def list_evidence_packs(
    session: AsyncSession,
    *,
    invoice_id: UUID | None = None,
    limit: int = 50,
) -> list[EvidencePackRecord]:
    """List sealed evidence packs visible under tenant RLS."""
    rows = (await session.execute(_LIST_PACKS, {"invoice_id": invoice_id, "limit": limit})).all()
    return [_row_to_record(r) for r in rows]


async def get_evidence_pack(session: AsyncSession, pack_id: UUID) -> EvidencePackRecord:
    """Fetch one sealed evidence pack under tenant RLS."""
    row = (await session.execute(_LOAD_PACK, {"pack_id": pack_id})).first()
    if row is None:
        raise NotFoundError("Evidence pack not found.")
    return _row_to_record(row)


async def verify_stored_evidence_pack(
    session: AsyncSession, pack_id: UUID
) -> tuple[EvidencePackRecord, EvidencePackVerification]:
    """Load one evidence pack and verify its SHA-256 seal and internal invariants."""
    rec = await get_evidence_pack(session, pack_id)
    res = verify_evidence_pack(
        pack_json=rec.pack_json,
        expected_sha256=bytes.fromhex(rec.pack_sha256_hex),
    )
    return rec, res
