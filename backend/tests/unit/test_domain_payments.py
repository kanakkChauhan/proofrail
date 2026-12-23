"""Unit tests for M9 pure payment guards, idempotency payload hash, and ERP read-back."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from app.domain.errors import (
    ForbiddenError,
    IllegalTransitionError,
    ValidationError,
    VersionConflictError,
)
from app.domain.payments import (
    PaymentGuardInput,
    compute_payment_payload_sha256,
    erp_readback_matches,
    validate_idempotency_reuse,
    validate_payment_creation,
)


def _valid_input(**overrides: object) -> PaymentGuardInput:
    now = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)
    base: dict[str, object] = {
        "invoice_status": "APPROVED",
        "invoice_evidence_epoch": 2,
        "invoice_grand_total_paise": 118_000,
        "requested_amount_paise": 118_000,
        "approval_status": "approved",
        "approval_epoch": 2,
        "bank_account_status": "active",
        "fact_version_status": "verified",
        "has_open_bank_change": False,
        "last_bank_change_applied_at": now - timedelta(hours=48),
        "cooling_off_hours": 24,
        "now": now,
        "actor_user_id": uuid4(),
        "invoice_created_by": uuid4(),
        "invoice_extracted_by": uuid4(),
        "approval_decider_ids": frozenset({uuid4()}),
        "bank_change_actor_ids": frozenset({uuid4()}),
    }
    base.update(overrides)
    return PaymentGuardInput(**base)  # type: ignore[arg-type]


def test_payment_guard_passes_when_all_invariants_hold() -> None:
    validate_payment_creation(_valid_input())


def test_payment_guard_blocks_status_epoch_bank_cooling_off_amount_and_sod() -> None:
    with pytest.raises(IllegalTransitionError):
        validate_payment_creation(_valid_input(invoice_status="READY_FOR_PAYMENT"))

    with pytest.raises(IllegalTransitionError):
        validate_payment_creation(_valid_input(approval_status="superseded"))

    with pytest.raises(VersionConflictError):
        validate_payment_creation(_valid_input(approval_epoch=1, invoice_evidence_epoch=2))

    with pytest.raises(IllegalTransitionError):
        validate_payment_creation(_valid_input(fact_version_status="proposed"))

    with pytest.raises(IllegalTransitionError):
        validate_payment_creation(_valid_input(has_open_bank_change=True))

    now = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)
    with pytest.raises(IllegalTransitionError):
        validate_payment_creation(
            _valid_input(last_bank_change_applied_at=now - timedelta(hours=4), now=now)
        )

    with pytest.raises(ValidationError):
        validate_payment_creation(_valid_input(requested_amount_paise=117_999))

    actor = uuid4()
    with pytest.raises(ForbiddenError):
        validate_payment_creation(_valid_input(actor_user_id=actor, invoice_extracted_by=actor))
    with pytest.raises(ForbiddenError):
        validate_payment_creation(
            _valid_input(actor_user_id=actor, approval_decider_ids=frozenset({actor}))
        )
    with pytest.raises(ForbiddenError):
        validate_payment_creation(
            _valid_input(actor_user_id=actor, bank_change_actor_ids=frozenset({actor}))
        )


def test_idempotency_hash_and_readback_matching() -> None:
    inv_id, appr_id, fv_id = uuid4(), uuid4(), uuid4()
    h1 = compute_payment_payload_sha256(
        invoice_id=inv_id,
        amount_paise=50_000,
        currency="INR",
        payee_account_hmac=b"hmac-1",
        ifsc="HDFC0000001",
        evidence_epoch=1,
        approval_id=appr_id,
        fact_version_id=fv_id,
    )
    h2 = compute_payment_payload_sha256(
        invoice_id=inv_id,
        amount_paise=50_001,
        currency="INR",
        payee_account_hmac=b"hmac-1",
        ifsc="HDFC0000001",
        evidence_epoch=1,
        approval_id=appr_id,
        fact_version_id=fv_id,
    )
    validate_idempotency_reuse(existing_payload_sha256=h1, requested_payload_sha256=h1)
    with pytest.raises(VersionConflictError):
        validate_idempotency_reuse(existing_payload_sha256=h1, requested_payload_sha256=h2)

    assert erp_readback_matches(
        expected_amount_paise=50_000,
        expected_payee_hmac=b"hmac-1",
        expected_reference="SIMERP-1",
        actual_status="CONFIRMED",
        actual_amount_paise=50_000,
        actual_payee_hmac=b"hmac-1",
        actual_reference="SIMERP-1",
    )
    assert not erp_readback_matches(
        expected_amount_paise=50_000,
        expected_payee_hmac=b"hmac-1",
        expected_reference="SIMERP-1",
        actual_status="CONFIRMED",
        actual_amount_paise=50_001,
        actual_payee_hmac=b"hmac-1",
        actual_reference="SIMERP-1",
    )
