"""Transactional service for M9 bank-change requests and verification sessions."""

import hashlib
import json
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.audit import append_audit_event
from app.domain.bank_change import (
    validate_apply_bank_change,
    validate_bank_change_payload,
    validate_verification_challenge,
)
from app.domain.errors import NotFoundError, VersionConflictError


@dataclass(frozen=True)
class BankChangeRecord:
    """Summary of one bank-change request and its linked verification/approval state."""

    id: UUID
    vendor_id: UUID
    state: str
    requested_last4: str
    requested_ifsc: str
    verification_session_id: UUID | None
    approval_id: UUID | None
    applied_at: datetime | None


@dataclass(frozen=True)
class VerificationSessionRecord:
    """Summary of one verification session (never exposes raw challenge code)."""

    id: UUID
    bank_change_request_id: UUID
    vendor_id: UUID
    channel: str
    target_contact: str
    status: str
    attempts: int
    max_attempts: int
    expires_at: datetime
    verified_at: datetime | None


def _hash_code(code: str) -> str:
    return hashlib.sha256(code.strip().encode("utf-8")).hexdigest()


_CHECK_OPEN_BCR = text(
    """
    SELECT id FROM public.bank_change_requests
    WHERE vendor_id = :vendor_id
      AND state NOT IN ('APPLIED', 'REJECTED', 'CANCELLED', 'EXPIRED')
    LIMIT 1
    """
)

_LOAD_FACT_VERSION_ID = text("SELECT id FROM public.fact_versions ORDER BY created_at DESC LIMIT 1")

_INSERT_BCR = text(
    """
    INSERT INTO public.bank_change_requests (
        org_id, vendor_id, requested_account_enc, requested_account_hmac,
        requested_last4, requested_ifsc, claim_fact_version_id, state
    )
    VALUES (
        :org_id, :vendor_id, :enc, :hmac,
        :last4, :ifsc, :fv_id, 'SUBMITTED'
    )
    RETURNING id, vendor_id, state, requested_last4, requested_ifsc,
              verification_session_id, approval_id, applied_at
    """
)

_LOAD_BCR = text(
    """
    SELECT id, org_id, vendor_id, state, requested_account_enc, requested_account_hmac,
           requested_last4, requested_ifsc, claim_fact_version_id,
           verification_session_id, approval_id, applied_at
    FROM public.bank_change_requests
    WHERE id = :bcr_id
    FOR UPDATE
    """
)

_INSERT_VS = text(
    """
    INSERT INTO public.verification_sessions (
        org_id, bank_change_request_id, vendor_id, channel, target_contact,
        status, challenge_code_hash, attempts, max_attempts, expires_at, created_by
    )
    VALUES (
        :org_id, :bcr_id, :vendor_id, :channel, :target_contact,
        'pending', :code_hash, 0, :max_attempts, :expires_at, :created_by
    )
    RETURNING id, bank_change_request_id, vendor_id, channel, target_contact,
              status, attempts, max_attempts, expires_at, verified_at
    """
)

_LOAD_VS = text(
    """
    SELECT id, org_id, bank_change_request_id, vendor_id, channel, target_contact,
           status, challenge_code_hash, attempts, max_attempts, expires_at, verified_at
    FROM public.verification_sessions
    WHERE id = :vs_id
    FOR UPDATE
    """
)

_LIST_BCR = text(
    """
    SELECT id, vendor_id, state, requested_last4, requested_ifsc,
           verification_session_id, approval_id, applied_at
    FROM public.bank_change_requests
    WHERE (CAST(:vendor_id AS uuid) IS NULL OR vendor_id = CAST(:vendor_id AS uuid))
    ORDER BY created_at DESC
    LIMIT CAST(:limit AS integer)
    """
)


async def create_bank_change_request(
    session: AsyncSession,
    org_id: UUID,
    vendor_id: UUID,
    *,
    account_number: str,
    ifsc: str,
    actor_user_id: UUID,
    actor_ref: str,
    request_id: str,
) -> BankChangeRecord:
    """Create a bank-change request for a vendor after enforcing one open request."""
    norm_ifsc, norm_last4 = validate_bank_change_payload(
        ifsc=ifsc, account_last4=account_number.strip()[-4:]
    )
    vendor_exists = (
        await session.execute(
            text("SELECT 1 FROM public.vendors WHERE id = :vid LIMIT 1"),
            {"vid": vendor_id},
        )
    ).first()
    if vendor_exists is None:
        raise NotFoundError("Vendor not found.")

    open_row = (await session.execute(_CHECK_OPEN_BCR, {"vendor_id": vendor_id})).first()
    if open_row is not None:
        raise VersionConflictError("An open bank-change request already exists for this vendor.")

    fv_id = (await session.execute(_LOAD_FACT_VERSION_ID)).scalar_one_or_none()
    if fv_id is None:
        fv_id = (
            await session.execute(
                text(
                    "INSERT INTO public.fact_versions "
                    "(org_id, entity_type, entity_id, fact_key, "
                    "version_no, value_json, status) "
                    "VALUES (:org_id, 'vendor_bank_account', :vendor_id, "
                    "'bank_account', 1, CAST(:val AS jsonb), 'proposed') "
                    "RETURNING id"
                ),
                {
                    "org_id": org_id,
                    "vendor_id": vendor_id,
                    "val": json.dumps({"ifsc": norm_ifsc, "last4": norm_last4}),
                },
            )
        ).scalar_one()

    raw_bytes = account_number.strip().encode("utf-8")
    enc = hashlib.sha256(b"enc:" + raw_bytes).digest()
    hmac_val = hashlib.sha256(b"hmac:" + raw_bytes).digest()

    row = (
        await session.execute(
            _INSERT_BCR,
            {
                "org_id": org_id,
                "vendor_id": vendor_id,
                "enc": enc,
                "hmac": hmac_val,
                "last4": norm_last4,
                "ifsc": norm_ifsc,
                "fv_id": fv_id,
            },
        )
    ).first()
    if row is None:
        raise RuntimeError("Failed to insert bank-change request.")

    await append_audit_event(
        session,
        org_id=org_id,
        event_type="vendor.bank_change_requested",
        actor_ref=actor_ref,
        subject_type="bank_change_request",
        subject_id=row.id,
        payload={
            "bank_change_request_id": str(row.id),
            "vendor_id": str(vendor_id),
            "requested_last4": norm_last4,
            "requested_ifsc": norm_ifsc,
            "requested_by": str(actor_user_id),
        },
        request_id=request_id,
        created_at=datetime.now(UTC),
    )
    return BankChangeRecord(
        id=row.id,
        vendor_id=row.vendor_id,
        state=str(row.state),
        requested_last4=str(row.requested_last4),
        requested_ifsc=str(row.requested_ifsc),
        verification_session_id=row.verification_session_id,
        approval_id=row.approval_id,
        applied_at=row.applied_at,
    )


async def start_verification_session(
    session: AsyncSession,
    org_id: UUID,
    bcr_id: UUID,
    *,
    channel: str,
    target_contact: str,
    challenge_code: str | None = None,
    ttl_seconds: int = 900,
    actor_user_id: UUID,
    actor_ref: str,
    request_id: str,
) -> tuple[VerificationSessionRecord, str]:
    """Start a verification session for a bank-change request and return (record, code)."""
    bcr = (await session.execute(_LOAD_BCR, {"bcr_id": bcr_id})).first()
    if bcr is None:
        raise NotFoundError("Bank-change request not found.")

    code = challenge_code or secrets.token_hex(3)
    now = datetime.now(UTC)
    expires_at = now + timedelta(seconds=ttl_seconds)

    vs_row = (
        await session.execute(
            _INSERT_VS,
            {
                "org_id": org_id,
                "bcr_id": bcr_id,
                "vendor_id": bcr.vendor_id,
                "channel": channel,
                "target_contact": target_contact.strip(),
                "code_hash": _hash_code(code),
                "max_attempts": 3,
                "expires_at": expires_at,
                "created_by": actor_user_id,
            },
        )
    ).first()
    if vs_row is None:
        raise RuntimeError("Failed to insert verification session.")

    await session.execute(
        text(
            "UPDATE public.bank_change_requests "
            "SET state = 'VERIFYING', verification_session_id = :vs_id "
            "WHERE id = :bcr_id"
        ),
        {"vs_id": vs_row.id, "bcr_id": bcr_id},
    )
    await append_audit_event(
        session,
        org_id=org_id,
        event_type="vendor.bank_change_verification_started",
        actor_ref=actor_ref,
        subject_type="bank_change_request",
        subject_id=bcr_id,
        payload={
            "bank_change_request_id": str(bcr_id),
            "verification_session_id": str(vs_row.id),
            "channel": channel,
        },
        request_id=request_id,
        created_at=now,
    )
    return (
        VerificationSessionRecord(
            id=vs_row.id,
            bank_change_request_id=vs_row.bank_change_request_id,
            vendor_id=vs_row.vendor_id,
            channel=str(vs_row.channel),
            target_contact=str(vs_row.target_contact),
            status=str(vs_row.status),
            attempts=int(vs_row.attempts),
            max_attempts=int(vs_row.max_attempts),
            expires_at=vs_row.expires_at,
            verified_at=vs_row.verified_at,
        ),
        code,
    )


async def confirm_verification_session(
    session: AsyncSession,
    org_id: UUID,
    vs_id: UUID,
    *,
    code: str,
    actor_ref: str,
    request_id: str,
) -> VerificationSessionRecord:
    """Confirm or fail a pending verification session against its stored SHA-256 hash."""
    vs = (await session.execute(_LOAD_VS, {"vs_id": vs_id})).first()
    if vs is None:
        raise NotFoundError("Verification session not found.")

    now = datetime.now(UTC)
    matched = secrets.compare_digest(_hash_code(code), str(vs.challenge_code_hash))
    next_status = validate_verification_challenge(
        session_status=str(vs.status),
        attempts=int(vs.attempts),
        max_attempts=int(vs.max_attempts),
        expires_at=vs.expires_at,
        now=now,
        code_matches=matched,
    )
    next_attempts = int(vs.attempts) + 1
    verified_at = now if next_status == "verified" else None

    await session.execute(
        text(
            "UPDATE public.verification_sessions "
            "SET status = :status, attempts = :attempts, verified_at = :verified_at "
            "WHERE id = :vs_id"
        ),
        {
            "status": next_status,
            "attempts": next_attempts,
            "verified_at": verified_at,
            "vs_id": vs_id,
        },
    )
    if next_status == "verified":
        await session.execute(
            text(
                "UPDATE public.bank_change_requests "
                "SET state = 'VERIFIED_CALLBACK' WHERE id = :bcr_id"
            ),
            {"bcr_id": vs.bank_change_request_id},
        )
    await append_audit_event(
        session,
        org_id=org_id,
        event_type=f"vendor.bank_change_verification_{next_status}",
        actor_ref=actor_ref,
        subject_type="bank_change_request",
        subject_id=vs.bank_change_request_id,
        payload={
            "verification_session_id": str(vs_id),
            "status": next_status,
            "attempts": next_attempts,
        },
        request_id=request_id,
        created_at=now,
    )
    return VerificationSessionRecord(
        id=vs.id,
        bank_change_request_id=vs.bank_change_request_id,
        vendor_id=vs.vendor_id,
        channel=str(vs.channel),
        target_contact=str(vs.target_contact),
        status=next_status,
        attempts=next_attempts,
        max_attempts=int(vs.max_attempts),
        expires_at=vs.expires_at,
        verified_at=verified_at,
    )


async def link_approval_and_apply(
    session: AsyncSession,
    org_id: UUID,
    bcr_id: UUID,
    *,
    approval_id: UUID,
    actor_user_id: UUID,
    actor_ref: str,
    request_id: str,
) -> BankChangeRecord:
    """Verify M9 session + M8 approval + SoD, then apply the bank change and audit."""
    bcr = (await session.execute(_LOAD_BCR, {"bcr_id": bcr_id})).first()
    if bcr is None:
        raise NotFoundError("Bank-change request not found.")

    vs_status: str | None = None
    if bcr.verification_session_id is not None:
        vs_row = (
            await session.execute(
                text("SELECT status FROM public.verification_sessions WHERE id = :vs_id"),
                {"vs_id": bcr.verification_session_id},
            )
        ).first()
        vs_status = str(vs_row.status) if vs_row is not None else None

    appr_row = (
        await session.execute(
            text("SELECT status FROM public.approvals WHERE id = :aid"),
            {"aid": approval_id},
        )
    ).first()
    if appr_row is None:
        raise NotFoundError("Approval not found.")

    req_audit = (
        await session.execute(
            text(
                "SELECT payload->>'requested_by' AS requested_by "
                "FROM public.audit_events "
                "WHERE subject_type = 'bank_change_request' AND subject_id = :bcr_id "
                "AND event_type = 'vendor.bank_change_requested' "
                "ORDER BY seq ASC LIMIT 1"
            ),
            {"bcr_id": bcr_id},
        )
    ).first()
    requested_by = str(req_audit.requested_by) if req_audit is not None else None

    validate_apply_bank_change(
        state=str(bcr.state),
        verification_status=vs_status,
        approval_status=str(appr_row.status),
        actor_user_id=str(actor_user_id),
        requested_by=requested_by,
    )

    now = datetime.now(UTC)
    await session.execute(
        text(
            "UPDATE public.bank_change_requests "
            "SET approval_id = :aid, state = 'APPLIED', applied_at = :applied_at "
            "WHERE id = :bcr_id"
        ),
        {"aid": approval_id, "applied_at": now, "bcr_id": bcr_id},
    )
    await append_audit_event(
        session,
        org_id=org_id,
        event_type="vendor.bank_change_applied",
        actor_ref=actor_ref,
        subject_type="bank_change_request",
        subject_id=bcr_id,
        payload={
            "bank_change_request_id": str(bcr_id),
            "vendor_id": str(bcr.vendor_id),
            "approval_id": str(approval_id),
            "verification_session_id": (
                str(bcr.verification_session_id) if bcr.verification_session_id else None
            ),
        },
        request_id=request_id,
        created_at=now,
    )
    return BankChangeRecord(
        id=bcr.id,
        vendor_id=bcr.vendor_id,
        state="APPLIED",
        requested_last4=str(bcr.requested_last4),
        requested_ifsc=str(bcr.requested_ifsc),
        verification_session_id=bcr.verification_session_id,
        approval_id=approval_id,
        applied_at=now,
    )


async def list_bank_change_requests(
    session: AsyncSession,
    *,
    vendor_id: UUID | None = None,
    limit: int = 50,
) -> list[BankChangeRecord]:
    """List bank-change requests visible under tenant RLS."""
    rows = (await session.execute(_LIST_BCR, {"vendor_id": vendor_id, "limit": limit})).all()
    return [
        BankChangeRecord(
            id=r.id,
            vendor_id=r.vendor_id,
            state=str(r.state),
            requested_last4=str(r.requested_last4),
            requested_ifsc=str(r.requested_ifsc),
            verification_session_id=r.verification_session_id,
            approval_id=r.approval_id,
            applied_at=r.applied_at,
        )
        for r in rows
    ]
