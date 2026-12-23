"""Pure fail-closed domain guards for M9 payment creation, idempotency, and ERP read-back."""

import hashlib
import hmac
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from app.domain.errors import (
    ForbiddenError,
    IllegalTransitionError,
    ValidationError,
    VersionConflictError,
)


@dataclass(frozen=True)
class PaymentGuardInput:
    """All inputs needed to validate whether a payment instruction may be created."""

    invoice_status: str
    invoice_evidence_epoch: int
    invoice_grand_total_paise: int
    requested_amount_paise: int
    approval_status: str | None
    approval_epoch: int | None
    bank_account_status: str | None
    fact_version_status: str | None
    has_open_bank_change: bool
    last_bank_change_applied_at: datetime | None
    cooling_off_hours: int
    now: datetime
    actor_user_id: UUID
    invoice_created_by: UUID | None
    invoice_extracted_by: UUID | None
    approval_decider_ids: frozenset[UUID]
    bank_change_actor_ids: frozenset[UUID]


def compute_payment_payload_sha256(
    *,
    invoice_id: UUID,
    amount_paise: int,
    currency: str,
    payee_account_hmac: bytes,
    ifsc: str,
    evidence_epoch: int,
    approval_id: UUID,
    fact_version_id: UUID,
) -> bytes:
    """Deterministic SHA-256 digest of canonical payment payload for idempotency checks."""
    canonical = "|".join(
        (
            str(invoice_id),
            str(amount_paise),
            currency.strip().upper(),
            payee_account_hmac.hex(),
            ifsc.strip().upper(),
            str(evidence_epoch),
            str(approval_id),
            str(fact_version_id),
        )
    )
    return hashlib.sha256(canonical.encode("utf-8")).digest()


def validate_idempotency_reuse(
    *,
    existing_payload_sha256: bytes,
    requested_payload_sha256: bytes,
) -> None:
    """Reject idempotency key reuse when the canonical payload differs."""
    if not hmac.compare_digest(existing_payload_sha256, requested_payload_sha256):
        raise VersionConflictError(
            "Idempotency key was already used with a different payment payload.",
            details={"reason": "idempotency_payload_mismatch"},
        )


def validate_payment_creation(inp: PaymentGuardInput) -> None:
    """Fail-closed guard for creating a payment instruction."""
    if inp.invoice_status != "APPROVED":
        raise IllegalTransitionError(
            f"Invoice must be APPROVED before payment (current: {inp.invoice_status}).",
            details={"reason": "invoice_not_approved", "status": inp.invoice_status},
        )
    if inp.approval_status != "approved":
        raise IllegalTransitionError(
            "Payment requires a valid non-superseded approved M8 approval.",
            details={"reason": "approval_not_valid", "approval_status": inp.approval_status},
        )
    if inp.approval_epoch != inp.invoice_evidence_epoch:
        raise VersionConflictError(
            "Approval evidence_epoch does not match current invoice evidence_epoch.",
            details={
                "reason": "stale_evidence_epoch",
                "approval_epoch": inp.approval_epoch,
                "invoice_epoch": inp.invoice_evidence_epoch,
            },
        )
    if inp.bank_account_status != "active" or inp.fact_version_status != "verified":
        raise IllegalTransitionError(
            "Payee bank account must resolve to an active, VERIFIED fact_version.",
            details={
                "reason": "bank_account_unverified",
                "bank_account_status": inp.bank_account_status,
                "fact_version_status": inp.fact_version_status,
            },
        )
    if inp.has_open_bank_change:
        raise IllegalTransitionError(
            "Payment blocked: vendor has an open bank-change request.",
            details={"reason": "open_bank_change_request"},
        )
    if inp.last_bank_change_applied_at is not None and inp.cooling_off_hours > 0:
        elapsed = inp.now - inp.last_bank_change_applied_at
        if elapsed < timedelta(hours=inp.cooling_off_hours):
            raise IllegalTransitionError(
                "Payment blocked: vendor bank account is inside the cooling-off window.",
                details={
                    "reason": "bank_change_cooling_off",
                    "cooling_off_hours": inp.cooling_off_hours,
                },
            )
    if (
        inp.requested_amount_paise <= 0
        or inp.requested_amount_paise != inp.invoice_grand_total_paise
    ):
        raise ValidationError(
            "Payment amount must exactly match the approved invoice grand total in integer paise.",
            details={
                "reason": "amount_mismatch",
                "requested_amount_paise": inp.requested_amount_paise,
                "approved_amount_paise": inp.invoice_grand_total_paise,
            },
        )
    if inp.invoice_created_by is not None and inp.actor_user_id == inp.invoice_created_by:
        raise ForbiddenError(
            "Segregation of duties: invoice creator cannot initiate payment.",
            details={"reason": "sod_invoice_creator"},
        )
    if inp.invoice_extracted_by is not None and inp.actor_user_id == inp.invoice_extracted_by:
        raise ForbiddenError(
            "Segregation of duties: invoice extractor cannot initiate payment.",
            details={"reason": "sod_invoice_extractor"},
        )
    if inp.actor_user_id in inp.approval_decider_ids:
        raise ForbiddenError(
            "Segregation of duties: invoice approver cannot initiate payment.",
            details={"reason": "sod_approver"},
        )
    if inp.actor_user_id in inp.bank_change_actor_ids:
        raise ForbiddenError(
            "Segregation of duties: bank-change maker or checker cannot initiate payment.",
            details={"reason": "sod_bank_change_actor"},
        )


def erp_readback_matches(
    *,
    expected_amount_paise: int,
    expected_payee_hmac: bytes,
    expected_reference: str,
    actual_status: str,
    actual_amount_paise: int,
    actual_payee_hmac: bytes,
    actual_reference: str,
) -> bool:
    """Confirm payment only when ERP read-back status, amount, payee HMAC, and ref match."""
    return (
        actual_status == "CONFIRMED"
        and actual_amount_paise == expected_amount_paise
        and hmac.compare_digest(actual_payee_hmac, expected_payee_hmac)
        and actual_reference == expected_reference
    )
