"""Transactional M9 payment service with two-phase ERP submission and reconciliation.

Invariant: no DB transaction is held open across any ERP call. Phase 1 commits SENT,
the ERP submit + read-back runs with no open transaction, and Phase 2 opens a fresh
transaction (re-binding RLS tenant context) to record CONFIRMED/FAILED + audit events.
Secrets and raw account numbers are never logged or written to audit payloads.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.audit import append_audit_event
from app.db.session import set_tenant_context
from app.domain.errors import (
    DependencyUnavailableError,
    IllegalTransitionError,
    NotFoundError,
)
from app.domain.payments import (
    PaymentGuardInput,
    compute_payment_payload_sha256,
    erp_readback_matches,
    validate_idempotency_reuse,
    validate_payment_creation,
)
from app.erp.simulated import ErpServerError, ErpTimeoutError, SimulatedErpClient


class ErpUnavailableError(DependencyUnavailableError):
    """Raised when the ERP call fails transiently after SENT is durably persisted."""


@dataclass(frozen=True)
class PaymentRecord:
    """Public summary of a payment instruction (never exposes raw account number)."""

    id: UUID
    invoice_id: UUID
    amount_paise: int
    currency: str
    ifsc: str
    idempotency_key: str
    status: str
    evidence_epoch: int
    approval_id: UUID
    fact_version_id: UUID
    erp_reference: str | None
    failure_reason: str | None
    sent_at: datetime | None
    confirmed_at: datetime | None


@dataclass(frozen=True)
class ReconcileSummary:
    """Outcome counters for a reconciliation pass."""

    checked: int
    confirmed: int
    failed: int
    still_pending: int


_LOAD_EXISTING_BY_KEY = text(
    """
    SELECT id, invoice_id, amount_paise, currency, payee_account_hmac, ifsc,
           idempotency_key, payload_sha256, status, evidence_epoch, approval_id,
           fact_version_id, erp_reference, failure_reason, sent_at, confirmed_at
    FROM public.payment_instructions
    WHERE idempotency_key = :key
    FOR UPDATE
    """
)

_LOCK_INVOICE_CONTEXT = text(
    """
    SELECT i.id AS invoice_id,
           i.status AS invoice_status,
           i.evidence_epoch AS evidence_epoch,
           i.vendor_id AS vendor_id,
           v.grand_total_paise AS grand_total_paise,
           v.currency AS currency,
           d.created_by AS doc_created_by,
           (
               SELECT dv.uploaded_by
               FROM public.document_versions AS dv
               WHERE dv.document_id = i.source_document_id
               ORDER BY dv.version_no DESC
               LIMIT 1
           ) AS extracted_by
    FROM public.invoices AS i
    JOIN public.documents AS d ON d.id = i.source_document_id
    LEFT JOIN public.invoice_versions AS v ON v.id = i.current_version_id
    WHERE i.id = :invoice_id
    FOR UPDATE OF i
    """
)

_LOAD_LATEST_APPROVAL = text(
    """
    SELECT id, status, evidence_epoch
    FROM public.approvals
    WHERE invoice_id = :invoice_id
    ORDER BY created_at DESC
    LIMIT 1
    """
)

_LOAD_APPROVAL_DECIDERS = text(
    """
    SELECT actor_user_id
    FROM public.approval_decisions
    WHERE approval_id = :approval_id AND actor_user_id IS NOT NULL
    """
)

_LOAD_PRIMARY_BANK = text(
    """
    SELECT b.account_hmac, b.ifsc, b.status AS bank_status,
           b.fact_version_id, fv.status AS fact_status
    FROM public.vendor_bank_accounts AS b
    JOIN public.fact_versions AS fv ON fv.id = b.fact_version_id
    WHERE b.vendor_id = :vendor_id AND b.is_primary = true
    ORDER BY b.created_at DESC
    LIMIT 1
    """
)

_CHECK_OPEN_BANK_CHANGE = text(
    """
    SELECT 1 FROM public.bank_change_requests
    WHERE vendor_id = :vendor_id
      AND state NOT IN ('APPLIED', 'REJECTED', 'CANCELLED', 'EXPIRED')
    LIMIT 1
    """
)

_LOAD_LAST_APPLIED_BANK_CHANGE = text(
    """
    SELECT id, applied_at
    FROM public.bank_change_requests
    WHERE vendor_id = :vendor_id AND state = 'APPLIED' AND applied_at IS NOT NULL
    ORDER BY applied_at DESC
    LIMIT 1
    """
)

_LOAD_BANK_CHANGE_ACTORS = text(
    """
    SELECT actor_ref, payload->>'requested_by' AS requested_by
    FROM public.audit_events
    WHERE subject_type = 'bank_change_request'
      AND subject_id IN (
          SELECT id FROM public.bank_change_requests WHERE vendor_id = :vendor_id
      )
    """
)

_INSERT_PAYMENT = text(
    """
    INSERT INTO public.payment_instructions (
        org_id, invoice_id, amount_paise, currency, payee_account_hmac, ifsc,
        idempotency_key, payload_sha256, status, evidence_epoch, approval_id,
        fact_version_id, created_by
    )
    VALUES (
        :org_id, :invoice_id, :amount_paise, :currency, :payee_hmac, :ifsc,
        :key, :payload_sha, 'CREATED', :epoch, :approval_id, :fv_id, :created_by
    )
    RETURNING id, invoice_id, amount_paise, currency, ifsc, idempotency_key,
              status, evidence_epoch, approval_id, fact_version_id,
              erp_reference, failure_reason, sent_at, confirmed_at
    """
)

_INSERT_HISTORY = text(
    """
    INSERT INTO public.payment_status_history (
        org_id, payment_instruction_id, from_status, to_status,
        actor_ref, erp_reference, reason
    )
    VALUES (:org_id, :pid, :from_status, :to_status, :actor_ref, :erp_ref, :reason)
    """
)

_LIST_PAYMENTS = text(
    """
    SELECT id, invoice_id, amount_paise, currency, ifsc, idempotency_key,
           status, evidence_epoch, approval_id, fact_version_id,
           erp_reference, failure_reason, sent_at, confirmed_at
    FROM public.payment_instructions
    WHERE (CAST(:invoice_id AS uuid) IS NULL OR invoice_id = CAST(:invoice_id AS uuid))
    ORDER BY created_at DESC
    LIMIT CAST(:limit AS integer)
    """
)


def _extract_uuid_from_actor_ref(ref: str | None) -> UUID | None:
    if not ref or not ref.startswith("user:"):
        return None
    try:
        return UUID(ref.split(":", 1)[1])
    except ValueError:
        return None


def _row_to_record(r: Any) -> PaymentRecord:
    return PaymentRecord(
        id=r.id,
        invoice_id=r.invoice_id,
        amount_paise=int(r.amount_paise),
        currency=str(r.currency).strip(),
        ifsc=str(r.ifsc).strip(),
        idempotency_key=str(r.idempotency_key),
        status=str(r.status),
        evidence_epoch=int(r.evidence_epoch),
        approval_id=r.approval_id,
        fact_version_id=r.fact_version_id,
        erp_reference=r.erp_reference,
        failure_reason=r.failure_reason,
        sent_at=r.sent_at,
        confirmed_at=r.confirmed_at,
    )


async def create_and_submit_payment(
    session: AsyncSession,
    org_id: UUID,
    invoice_id: UUID,
    *,
    amount_paise: int,
    idempotency_key: str,
    actor_user_id: UUID,
    actor_ref: str,
    request_id: str,
    erp_client: SimulatedErpClient,
    cooling_off_hours: int = 24,
) -> PaymentRecord:
    """Create and submit a payment using two separate DB transactions around the ERP call."""
    # --- TRANSACTION 1: guard, persist CREATED -> SENT, commit before ERP I/O ---
    await set_tenant_context(session, org_id)
    now = datetime.now(UTC)

    inv = (await session.execute(_LOCK_INVOICE_CONTEXT, {"invoice_id": invoice_id})).first()
    if inv is None:
        raise NotFoundError("Invoice not found.")
    if inv.vendor_id is None or inv.grand_total_paise is None:
        raise IllegalTransitionError("Invoice missing vendor or current version amount.")

    appr = (await session.execute(_LOAD_LATEST_APPROVAL, {"invoice_id": invoice_id})).first()
    bank = (await session.execute(_LOAD_PRIMARY_BANK, {"vendor_id": inv.vendor_id})).first()

    existing = (
        await session.execute(_LOAD_EXISTING_BY_KEY, {"key": idempotency_key.strip()})
    ).first()
    if existing is not None:
        candidate_approval_id = appr.id if appr is not None else existing.approval_id
        candidate_fv_id = bank.fact_version_id if bank is not None else existing.fact_version_id
        candidate_hmac = (
            bytes(bank.account_hmac) if bank is not None else bytes(existing.payee_account_hmac)
        )
        candidate_ifsc = str(bank.ifsc).strip() if bank is not None else str(existing.ifsc).strip()
        req_sha = compute_payment_payload_sha256(
            invoice_id=invoice_id,
            amount_paise=amount_paise,
            currency=str(inv.currency or "INR").strip(),
            payee_account_hmac=candidate_hmac,
            ifsc=candidate_ifsc,
            evidence_epoch=int(inv.evidence_epoch),
            approval_id=candidate_approval_id,
            fact_version_id=candidate_fv_id,
        )
        validate_idempotency_reuse(
            existing_payload_sha256=bytes(existing.payload_sha256),
            requested_payload_sha256=req_sha,
        )
        if str(existing.status) in ("CONFIRMED", "RECONCILED", "FAILED"):
            await session.commit()
            return _row_to_record(existing)
        # Retryable SENT state: commit Phase 1 and proceed to ERP call with same key.
        pid = existing.id
        payee_hmac = bytes(existing.payee_account_hmac)
        ifsc_str = str(existing.ifsc).strip()
        currency_str = str(existing.currency).strip()
        sent_amount = int(existing.amount_paise)
        await session.commit()
    else:
        decider_ids: set[UUID] = set()
        if appr is not None:
            for row in (
                await session.execute(_LOAD_APPROVAL_DECIDERS, {"approval_id": appr.id})
            ).all():
                if row.actor_user_id is not None:
                    decider_ids.add(row.actor_user_id)

        has_open_bcr = (
            await session.execute(_CHECK_OPEN_BANK_CHANGE, {"vendor_id": inv.vendor_id})
        ).first() is not None
        last_bcr = (
            await session.execute(_LOAD_LAST_APPLIED_BANK_CHANGE, {"vendor_id": inv.vendor_id})
        ).first()
        bcr_actor_ids: set[UUID] = set()
        for row in (
            await session.execute(_LOAD_BANK_CHANGE_ACTORS, {"vendor_id": inv.vendor_id})
        ).all():
            uid = _extract_uuid_from_actor_ref(row.actor_ref)
            if uid is not None:
                bcr_actor_ids.add(uid)
            if row.requested_by:
                try:
                    bcr_actor_ids.add(UUID(str(row.requested_by)))
                except ValueError:
                    pass

        validate_payment_creation(
            PaymentGuardInput(
                invoice_status=str(inv.invoice_status),
                invoice_evidence_epoch=int(inv.evidence_epoch),
                invoice_grand_total_paise=int(inv.grand_total_paise),
                requested_amount_paise=amount_paise,
                approval_status=str(appr.status) if appr is not None else None,
                approval_epoch=int(appr.evidence_epoch) if appr is not None else None,
                bank_account_status=str(bank.bank_status) if bank is not None else None,
                fact_version_status=str(bank.fact_status) if bank is not None else None,
                has_open_bank_change=has_open_bcr,
                last_bank_change_applied_at=last_bcr.applied_at if last_bcr is not None else None,
                cooling_off_hours=cooling_off_hours,
                now=now,
                actor_user_id=actor_user_id,
                invoice_created_by=inv.doc_created_by,
                invoice_extracted_by=inv.extracted_by,
                approval_decider_ids=frozenset(decider_ids),
                bank_change_actor_ids=frozenset(bcr_actor_ids),
            )
        )
        assert appr is not None and bank is not None
        payee_hmac = bytes(bank.account_hmac)
        ifsc_str = str(bank.ifsc).strip()
        currency_str = str(inv.currency or "INR").strip()
        sent_amount = amount_paise
        payload_sha = compute_payment_payload_sha256(
            invoice_id=invoice_id,
            amount_paise=sent_amount,
            currency=currency_str,
            payee_account_hmac=payee_hmac,
            ifsc=ifsc_str,
            evidence_epoch=int(inv.evidence_epoch),
            approval_id=appr.id,
            fact_version_id=bank.fact_version_id,
        )
        inserted = (
            await session.execute(
                _INSERT_PAYMENT,
                {
                    "org_id": org_id,
                    "invoice_id": invoice_id,
                    "amount_paise": sent_amount,
                    "currency": currency_str,
                    "payee_hmac": payee_hmac,
                    "ifsc": ifsc_str,
                    "key": idempotency_key.strip(),
                    "payload_sha": payload_sha,
                    "epoch": int(inv.evidence_epoch),
                    "approval_id": appr.id,
                    "fv_id": bank.fact_version_id,
                    "created_by": actor_user_id,
                },
            )
        ).first()
        if inserted is None:
            raise RuntimeError("Failed to insert payment instruction.")
        pid = inserted.id
        await session.execute(
            _INSERT_HISTORY,
            {
                "org_id": org_id,
                "pid": pid,
                "from_status": None,
                "to_status": "CREATED",
                "actor_ref": actor_ref,
                "erp_ref": None,
                "reason": "payment instruction created",
            },
        )
        await append_audit_event(
            session,
            org_id=org_id,
            event_type="payment.created",
            actor_ref=actor_ref,
            subject_type="invoice",
            subject_id=invoice_id,
            payload={
                "payment_id": str(pid),
                "amount_paise": sent_amount,
                "currency": currency_str,
                "ifsc": ifsc_str,
                "evidence_epoch": int(inv.evidence_epoch),
                "approval_id": str(appr.id),
                "fact_version_id": str(bank.fact_version_id),
            },
            request_id=request_id,
            created_at=now,
        )
        await session.execute(
            text(
                "UPDATE public.payment_instructions "
                "SET status = 'SENT', sent_at = :now WHERE id = :pid"
            ),
            {"now": now, "pid": pid},
        )
        await session.execute(
            _INSERT_HISTORY,
            {
                "org_id": org_id,
                "pid": pid,
                "from_status": "CREATED",
                "to_status": "SENT",
                "actor_ref": actor_ref,
                "erp_ref": None,
                "reason": "persisted SENT before ERP call",
            },
        )
        await session.execute(
            text("UPDATE public.invoices SET status = 'PAYMENT_IN_PROGRESS' WHERE id = :inv"),
            {"inv": invoice_id},
        )
        await append_audit_event(
            session,
            org_id=org_id,
            event_type="payment.sent",
            actor_ref=actor_ref,
            subject_type="invoice",
            subject_id=invoice_id,
            payload={"payment_id": str(pid), "idempotency_key": idempotency_key.strip()},
            request_id=request_id,
            created_at=now,
        )
        await session.commit()

    # --- NO DB TRANSACTION OPEN DURING ERP CALL ---
    try:
        submit_res = await erp_client.submit_payment(
            org_id=org_id,
            idempotency_key=idempotency_key.strip(),
            amount_paise=sent_amount,
            currency=currency_str,
            payee_account_hmac=payee_hmac,
            ifsc=ifsc_str,
        )
        readback = await erp_client.read_payment(
            org_id=org_id, erp_reference=submit_res.erp_reference
        )
    except (ErpTimeoutError, ErpServerError) as exc:
        raise ErpUnavailableError(
            "ERP call failed transiently; payment remains SENT and is safe to retry."
        ) from exc

    # --- TRANSACTION 2: record ERP outcome, history, invoice state, and audit ---
    await set_tenant_context(session, org_id)
    now2 = datetime.now(UTC)

    if readback is None or readback.status == "PENDING":
        await session.execute(
            text("UPDATE public.payment_instructions SET erp_reference = :ref WHERE id = :pid"),
            {"ref": submit_res.erp_reference, "pid": pid},
        )
        await append_audit_event(
            session,
            org_id=org_id,
            event_type="payment.pending_confirmation",
            actor_ref=actor_ref,
            subject_type="invoice",
            subject_id=invoice_id,
            payload={"payment_id": str(pid), "erp_reference": submit_res.erp_reference},
            request_id=request_id,
            created_at=now2,
        )
        updated = (
            await session.execute(_LOAD_EXISTING_BY_KEY, {"key": idempotency_key.strip()})
        ).first()
        await session.commit()
        assert updated is not None
        return _row_to_record(updated)

    matched = erp_readback_matches(
        expected_amount_paise=sent_amount,
        expected_payee_hmac=payee_hmac,
        expected_reference=submit_res.erp_reference,
        actual_status=readback.status,
        actual_amount_paise=readback.amount_paise,
        actual_payee_hmac=readback.payee_account_hmac,
        actual_reference=readback.erp_reference,
    )
    if matched:
        await session.execute(
            text(
                "UPDATE public.payment_instructions "
                "SET status = 'CONFIRMED', erp_reference = :ref, confirmed_at = :now "
                "WHERE id = :pid"
            ),
            {"ref": submit_res.erp_reference, "now": now2, "pid": pid},
        )
        await session.execute(
            _INSERT_HISTORY,
            {
                "org_id": org_id,
                "pid": pid,
                "from_status": "SENT",
                "to_status": "CONFIRMED",
                "actor_ref": actor_ref,
                "erp_ref": submit_res.erp_reference,
                "reason": "ERP read-back matched amount, payee hmac, and reference",
            },
        )
        await session.execute(
            text("UPDATE public.invoices SET status = 'PAID_VERIFIED' WHERE id = :inv"),
            {"inv": invoice_id},
        )
        await append_audit_event(
            session,
            org_id=org_id,
            event_type="payment.confirmed",
            actor_ref=actor_ref,
            subject_type="invoice",
            subject_id=invoice_id,
            payload={
                "payment_id": str(pid),
                "erp_reference": submit_res.erp_reference,
                "amount_paise": sent_amount,
            },
            request_id=request_id,
            created_at=now2,
        )
        await append_audit_event(
            session,
            org_id=org_id,
            event_type="invoice.paid_verified",
            actor_ref=actor_ref,
            subject_type="invoice",
            subject_id=invoice_id,
            payload={"payment_id": str(pid), "erp_reference": submit_res.erp_reference},
            request_id=request_id,
            created_at=now2,
        )
    else:
        reason = "erp_readback_mismatch"
        await session.execute(
            text(
                "UPDATE public.payment_instructions "
                "SET status = 'FAILED', erp_reference = :ref, failure_reason = :reason "
                "WHERE id = :pid"
            ),
            {"ref": submit_res.erp_reference, "reason": reason, "pid": pid},
        )
        await session.execute(
            _INSERT_HISTORY,
            {
                "org_id": org_id,
                "pid": pid,
                "from_status": "SENT",
                "to_status": "FAILED",
                "actor_ref": actor_ref,
                "erp_ref": submit_res.erp_reference,
                "reason": reason,
            },
        )
        await session.execute(
            text("UPDATE public.invoices SET status = 'EXCEPTION' WHERE id = :inv"),
            {"inv": invoice_id},
        )
        await append_audit_event(
            session,
            org_id=org_id,
            event_type="payment.failed",
            actor_ref=actor_ref,
            subject_type="invoice",
            subject_id=invoice_id,
            payload={
                "payment_id": str(pid),
                "erp_reference": submit_res.erp_reference,
                "reason": reason,
            },
            request_id=request_id,
            created_at=now2,
        )

    final_row = (
        await session.execute(_LOAD_EXISTING_BY_KEY, {"key": idempotency_key.strip()})
    ).first()
    await session.commit()
    assert final_row is not None
    return _row_to_record(final_row)


async def reconcile_stale_payments(
    session: AsyncSession,
    org_id: UUID,
    *,
    erp_client: SimulatedErpClient,
    timeout_seconds: int = 300,
    actor_ref: str = "system:reconcile",
    request_id: str = "reconcile",
) -> ReconcileSummary:
    """Re-read stale SENT payments from ERP outside a DB txn, then settle in a fresh txn."""
    await set_tenant_context(session, org_id)
    cutoff = datetime.now(UTC) - timedelta(seconds=timeout_seconds)
    stale_rows = (
        await session.execute(
            text(
                "SELECT id, invoice_id, amount_paise, payee_account_hmac, "
                "idempotency_key, erp_reference "
                "FROM public.payment_instructions "
                "WHERE status = 'SENT' AND sent_at IS NOT NULL AND sent_at <= :cutoff "
                "ORDER BY sent_at ASC"
            ),
            {"cutoff": cutoff},
        )
    ).all()
    await session.commit()

    checked = 0
    confirmed = 0
    failed = 0
    still_pending = 0

    for row in stale_rows:
        checked += 1
        readback = await erp_client.read_payment(
            org_id=org_id,
            erp_reference=row.erp_reference,
            idempotency_key=str(row.idempotency_key),
        )
        await set_tenant_context(session, org_id)
        now = datetime.now(UTC)
        if readback is None or readback.status == "PENDING":
            still_pending += 1
            await session.commit()
            continue

        expected_ref = str(row.erp_reference or readback.erp_reference)
        matched = erp_readback_matches(
            expected_amount_paise=int(row.amount_paise),
            expected_payee_hmac=bytes(row.payee_account_hmac),
            expected_reference=expected_ref,
            actual_status=readback.status,
            actual_amount_paise=readback.amount_paise,
            actual_payee_hmac=readback.payee_account_hmac,
            actual_reference=readback.erp_reference,
        )
        if matched:
            confirmed += 1
            await session.execute(
                text(
                    "UPDATE public.payment_instructions "
                    "SET status = 'RECONCILED', erp_reference = :ref, confirmed_at = :now "
                    "WHERE id = :pid"
                ),
                {"ref": readback.erp_reference, "now": now, "pid": row.id},
            )
            await session.execute(
                _INSERT_HISTORY,
                {
                    "org_id": org_id,
                    "pid": row.id,
                    "from_status": "SENT",
                    "to_status": "RECONCILED",
                    "actor_ref": actor_ref,
                    "erp_ref": readback.erp_reference,
                    "reason": "reconciled against ERP read-back",
                },
            )
            await session.execute(
                text("UPDATE public.invoices SET status = 'PAID_VERIFIED' WHERE id = :inv"),
                {"inv": row.invoice_id},
            )
            await append_audit_event(
                session,
                org_id=org_id,
                event_type="payment.reconciled",
                actor_ref=actor_ref,
                subject_type="invoice",
                subject_id=row.invoice_id,
                payload={"payment_id": str(row.id), "erp_reference": readback.erp_reference},
                request_id=request_id,
                created_at=now,
            )
            await append_audit_event(
                session,
                org_id=org_id,
                event_type="invoice.paid_verified",
                actor_ref=actor_ref,
                subject_type="invoice",
                subject_id=row.invoice_id,
                payload={"payment_id": str(row.id), "erp_reference": readback.erp_reference},
                request_id=request_id,
                created_at=now,
            )
        else:
            failed += 1
            await session.execute(
                text(
                    "UPDATE public.payment_instructions "
                    "SET status = 'FAILED', erp_reference = :ref, "
                    "failure_reason = 'reconcile_mismatch' WHERE id = :pid"
                ),
                {"ref": readback.erp_reference, "pid": row.id},
            )
            await session.execute(
                _INSERT_HISTORY,
                {
                    "org_id": org_id,
                    "pid": row.id,
                    "from_status": "SENT",
                    "to_status": "FAILED",
                    "actor_ref": actor_ref,
                    "erp_ref": readback.erp_reference,
                    "reason": "reconcile_mismatch",
                },
            )
            await session.execute(
                text("UPDATE public.invoices SET status = 'EXCEPTION' WHERE id = :inv"),
                {"inv": row.invoice_id},
            )
            await append_audit_event(
                session,
                org_id=org_id,
                event_type="payment.reconcile_mismatch",
                actor_ref=actor_ref,
                subject_type="invoice",
                subject_id=row.invoice_id,
                payload={"payment_id": str(row.id), "erp_reference": readback.erp_reference},
                request_id=request_id,
                created_at=now,
            )
        await session.commit()

    return ReconcileSummary(
        checked=checked,
        confirmed=confirmed,
        failed=failed,
        still_pending=still_pending,
    )


async def list_payments(
    session: AsyncSession,
    *,
    invoice_id: UUID | None = None,
    limit: int = 50,
) -> list[PaymentRecord]:
    """List payment instructions visible under tenant RLS."""
    rows = (await session.execute(_LIST_PAYMENTS, {"invoice_id": invoice_id, "limit": limit})).all()
    return [_row_to_record(r) for r in rows]
