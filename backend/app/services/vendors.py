"""Transactional service for M12 vendor master and pre-registered contact management."""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.audit import append_audit_event
from app.domain.errors import NotFoundError, VersionConflictError
from app.domain.vendors import (
    normalize_contact_payload,
    normalize_vendor_code,
    validate_contact_status_transition,
    validate_vendor_status_transition,
)


@dataclass(frozen=True)
class VendorContactRecord:
    """One pre-registered vendor contact point."""

    id: UUID
    vendor_id: UUID
    kind: str
    value: str
    label: str | None
    registered_via: str
    status: str
    registered_at: datetime


@dataclass(frozen=True)
class MaskedBankAccountRecord:
    """Masked trusted vendor bank account summary (never exposes ciphertext)."""

    id: UUID
    account_last4: str
    ifsc: str
    bank_name: str | None
    is_primary: bool
    status: str
    fact_version_id: UUID


@dataclass(frozen=True)
class VendorSummaryRecord:
    """Vendor header with primary masked bank metadata and active contact count."""

    id: UUID
    code: str
    legal_name: str
    trade_name: str | None
    gstin: str | None
    pan: str | None
    state_code: str | None
    status: str
    row_version: int
    evidence_epoch: int
    active_contact_count: int
    primary_ifsc: str | None
    primary_last4: str | None


@dataclass(frozen=True)
class VendorDetailRecord:
    """Vendor header with pre-registered contacts and masked bank accounts."""

    vendor: VendorSummaryRecord
    contacts: list[VendorContactRecord]
    bank_accounts: list[MaskedBankAccountRecord]


_LIST_VENDORS = text(
    """
    SELECT v.id, v.code, v.legal_name, v.trade_name, v.gstin, v.pan,
           v.state_code, v.status, v.row_version, v.evidence_epoch,
           COALESCE((
               SELECT count(*) FROM public.vendor_contacts AS c
               WHERE c.vendor_id = v.id AND c.status = 'active'
           ), 0) AS active_contact_count,
           (
               SELECT b.ifsc FROM public.vendor_bank_accounts AS b
               WHERE b.vendor_id = v.id AND b.is_primary = true
               ORDER BY b.created_at DESC LIMIT 1
           ) AS primary_ifsc,
           (
               SELECT b.account_last4 FROM public.vendor_bank_accounts AS b
               WHERE b.vendor_id = v.id AND b.is_primary = true
               ORDER BY b.created_at DESC LIMIT 1
           ) AS primary_last4
    FROM public.vendors AS v
    WHERE (CAST(:status AS text) IS NULL OR v.status = CAST(:status AS text))
      AND (
          CAST(:q AS text) IS NULL
          OR lower(v.code) LIKE '%' || lower(CAST(:q AS text)) || '%'
          OR lower(v.legal_name) LIKE '%' || lower(CAST(:q AS text)) || '%'
      )
    ORDER BY v.created_at DESC, v.id DESC
    LIMIT CAST(:limit AS integer)
    """
)

_LOAD_VENDOR_SUMMARY = text(
    """
    SELECT v.id, v.code, v.legal_name, v.trade_name, v.gstin, v.pan,
           v.state_code, v.status, v.row_version, v.evidence_epoch,
           COALESCE((
               SELECT count(*) FROM public.vendor_contacts AS c
               WHERE c.vendor_id = v.id AND c.status = 'active'
           ), 0) AS active_contact_count,
           (
               SELECT b.ifsc FROM public.vendor_bank_accounts AS b
               WHERE b.vendor_id = v.id AND b.is_primary = true
               ORDER BY b.created_at DESC LIMIT 1
           ) AS primary_ifsc,
           (
               SELECT b.account_last4 FROM public.vendor_bank_accounts AS b
               WHERE b.vendor_id = v.id AND b.is_primary = true
               ORDER BY b.created_at DESC LIMIT 1
           ) AS primary_last4
    FROM public.vendors AS v
    WHERE v.id = :vendor_id
    LIMIT 1
    """
)

_LOAD_CONTACTS = text(
    """
    SELECT id, vendor_id, kind, value, label, registered_via, status, registered_at
    FROM public.vendor_contacts
    WHERE vendor_id = :vendor_id
    ORDER BY created_at DESC, id DESC
    """
)

_LOAD_BANKS = text(
    """
    SELECT id, account_last4, ifsc, bank_name, is_primary, status, fact_version_id
    FROM public.vendor_bank_accounts
    WHERE vendor_id = :vendor_id
    ORDER BY is_primary DESC, created_at DESC
    """
)


def _to_summary(r: Any) -> VendorSummaryRecord:
    return VendorSummaryRecord(
        id=r.id,
        code=str(r.code),
        legal_name=str(r.legal_name),
        trade_name=r.trade_name,
        gstin=r.gstin,
        pan=r.pan,
        state_code=r.state_code,
        status=str(r.status),
        row_version=int(r.row_version),
        evidence_epoch=int(r.evidence_epoch),
        active_contact_count=int(r.active_contact_count),
        primary_ifsc=str(r.primary_ifsc).strip() if r.primary_ifsc else None,
        primary_last4=str(r.primary_last4).strip() if r.primary_last4 else None,
    )


def _to_contact(r: Any) -> VendorContactRecord:
    return VendorContactRecord(
        id=r.id,
        vendor_id=r.vendor_id,
        kind=str(r.kind),
        value=str(r.value),
        label=r.label,
        registered_via=str(r.registered_via),
        status=str(r.status),
        registered_at=r.registered_at,
    )


async def list_vendors(
    session: AsyncSession,
    *,
    status: str | None = None,
    q: str | None = None,
    limit: int = 50,
) -> list[VendorSummaryRecord]:
    """List tenant vendors with active contact counts and masked primary bank info."""
    rows = (
        await session.execute(
            _LIST_VENDORS,
            {
                "status": status,
                "q": q.strip() if q and q.strip() else None,
                "limit": limit,
            },
        )
    ).all()
    return [_to_summary(r) for r in rows]


async def get_vendor_detail(session: AsyncSession, vendor_id: UUID) -> VendorDetailRecord:
    """Load one vendor along with pre-registered contacts and masked bank accounts."""
    vrow = (await session.execute(_LOAD_VENDOR_SUMMARY, {"vendor_id": vendor_id})).first()
    if vrow is None:
        raise NotFoundError("Vendor not found.")
    crows = (await session.execute(_LOAD_CONTACTS, {"vendor_id": vendor_id})).all()
    brows = (await session.execute(_LOAD_BANKS, {"vendor_id": vendor_id})).all()
    return VendorDetailRecord(
        vendor=_to_summary(vrow),
        contacts=[_to_contact(c) for c in crows],
        bank_accounts=[
            MaskedBankAccountRecord(
                id=b.id,
                account_last4=str(b.account_last4).strip(),
                ifsc=str(b.ifsc).strip(),
                bank_name=b.bank_name,
                is_primary=bool(b.is_primary),
                status=str(b.status),
                fact_version_id=b.fact_version_id,
            )
            for b in brows
        ],
    )


async def create_vendor(
    session: AsyncSession,
    org_id: UUID,
    *,
    code: str,
    legal_name: str,
    trade_name: str | None,
    gstin: str | None,
    pan: str | None,
    state_code: str | None,
    actor_ref: str,
    request_id: str,
) -> VendorSummaryRecord:
    """Create an active vendor record and append an audit event."""
    norm_code = normalize_vendor_code(code)
    norm_gstin = gstin.strip().upper() if gstin and gstin.strip() else None
    norm_pan = pan.strip().upper() if pan and pan.strip() else None
    norm_state = state_code.strip() if state_code and state_code.strip() else None
    now = datetime.now(UTC)

    try:
        async with session.begin_nested():
            vid = (
                await session.execute(
                    text(
                        "INSERT INTO public.vendors "
                        "(org_id, code, legal_name, trade_name, gstin, pan, state_code, status) "
                        "VALUES (:org_id, :code, :legal_name, :trade_name, :gstin, :pan, "
                        ":state_code, 'active') RETURNING id"
                    ),
                    {
                        "org_id": org_id,
                        "code": norm_code,
                        "legal_name": legal_name.strip(),
                        "trade_name": trade_name.strip()
                        if trade_name and trade_name.strip()
                        else None,
                        "gstin": norm_gstin,
                        "pan": norm_pan,
                        "state_code": norm_state,
                    },
                )
            ).scalar_one()
    except IntegrityError as exc:
        raise VersionConflictError(
            "A vendor with this code or GSTIN already exists in the organization."
        ) from exc

    await append_audit_event(
        session,
        org_id=org_id,
        event_type="vendor.created",
        actor_ref=actor_ref,
        subject_type="vendor",
        subject_id=vid,
        payload={
            "vendor_id": str(vid),
            "code": norm_code,
            "legal_name": legal_name.strip(),
            "gstin": norm_gstin,
        },
        request_id=request_id,
        created_at=now,
    )
    row = (await session.execute(_LOAD_VENDOR_SUMMARY, {"vendor_id": vid})).first()
    assert row is not None
    return _to_summary(row)


async def update_vendor_status(
    session: AsyncSession,
    org_id: UUID,
    vendor_id: UUID,
    *,
    target_status: str,
    reason: str | None,
    actor_ref: str,
    request_id: str,
) -> VendorSummaryRecord:
    """Change vendor status (active/on_hold/blocked), bumping epoch & row_version."""
    cur = (
        await session.execute(
            text("SELECT id, status FROM public.vendors WHERE id = :vid FOR UPDATE"),
            {"vid": vendor_id},
        )
    ).first()
    if cur is None:
        raise NotFoundError("Vendor not found.")
    from_status = str(cur.status)
    validate_vendor_status_transition(current_status=from_status, target_status=target_status)

    now = datetime.now(UTC)
    await session.execute(
        text(
            "UPDATE public.vendors "
            "SET status = :st, row_version = row_version + 1, "
            "evidence_epoch = evidence_epoch + 1 "
            "WHERE id = :vid"
        ),
        {"st": target_status, "vid": vendor_id},
    )
    await append_audit_event(
        session,
        org_id=org_id,
        event_type="vendor.status_changed",
        actor_ref=actor_ref,
        subject_type="vendor",
        subject_id=vendor_id,
        payload={
            "vendor_id": str(vendor_id),
            "from_status": from_status,
            "to_status": target_status,
            "reason": reason.strip() if reason and reason.strip() else "",
        },
        request_id=request_id,
        created_at=now,
    )
    row = (await session.execute(_LOAD_VENDOR_SUMMARY, {"vendor_id": vendor_id})).first()
    assert row is not None
    return _to_summary(row)


async def register_vendor_contact(
    session: AsyncSession,
    org_id: UUID,
    vendor_id: UUID,
    *,
    kind: str,
    value: str,
    label: str | None,
    registered_via: str,
    actor_user_id: UUID,
    actor_ref: str,
    request_id: str,
) -> VendorContactRecord:
    """Register an active pre-registered contact for bank-change callbacks."""
    norm_kind, norm_value, norm_via = normalize_contact_payload(
        kind=kind, value=value, registered_via=registered_via
    )
    vnd = (
        await session.execute(
            text("SELECT id FROM public.vendors WHERE id = :vid FOR UPDATE"),
            {"vid": vendor_id},
        )
    ).first()
    if vnd is None:
        raise NotFoundError("Vendor not found.")

    now = datetime.now(UTC)
    try:
        async with session.begin_nested():
            crow = (
                await session.execute(
                    text(
                        "INSERT INTO public.vendor_contacts "
                        "(org_id, vendor_id, kind, value, label, registered_at, "
                        "registered_via, registered_by, status) "
                        "VALUES (:org_id, :vid, :kind, :val, :lbl, :now, :via, :uid, 'active') "
                        "RETURNING id, vendor_id, kind, value, label, registered_via, "
                        "status, registered_at"
                    ),
                    {
                        "org_id": org_id,
                        "vid": vendor_id,
                        "kind": norm_kind,
                        "val": norm_value,
                        "lbl": label.strip() if label and label.strip() else None,
                        "now": now,
                        "via": norm_via,
                        "uid": actor_user_id,
                    },
                )
            ).first()
    except IntegrityError as exc:
        raise VersionConflictError("This contact is already registered for the vendor.") from exc
    if crow is None:
        raise RuntimeError("Failed to insert vendor contact.")

    await session.execute(
        text(
            "UPDATE public.vendors "
            "SET row_version = row_version + 1, evidence_epoch = evidence_epoch + 1 "
            "WHERE id = :vid"
        ),
        {"vid": vendor_id},
    )
    await append_audit_event(
        session,
        org_id=org_id,
        event_type="vendor.contact_registered",
        actor_ref=actor_ref,
        subject_type="vendor",
        subject_id=vendor_id,
        payload={
            "vendor_id": str(vendor_id),
            "contact_id": str(crow.id),
            "kind": norm_kind,
            "registered_via": norm_via,
        },
        request_id=request_id,
        created_at=now,
    )
    return _to_contact(crow)


async def update_vendor_contact_status(
    session: AsyncSession,
    org_id: UUID,
    vendor_id: UUID,
    contact_id: UUID,
    *,
    target_status: str,
    reason: str | None,
    actor_ref: str,
    request_id: str,
) -> VendorContactRecord:
    """Transition a vendor contact between active, frozen, and terminal superseded."""
    cur = (
        await session.execute(
            text(
                "SELECT id, vendor_id, kind, value, label, registered_via, status, registered_at "
                "FROM public.vendor_contacts "
                "WHERE id = :cid AND vendor_id = :vid FOR UPDATE"
            ),
            {"cid": contact_id, "vid": vendor_id},
        )
    ).first()
    if cur is None:
        raise NotFoundError("Vendor contact not found.")
    from_status = str(cur.status)
    validate_contact_status_transition(current_status=from_status, target_status=target_status)

    now = datetime.now(UTC)
    updated = (
        await session.execute(
            text(
                "UPDATE public.vendor_contacts SET status = :st WHERE id = :cid "
                "RETURNING id, vendor_id, kind, value, label, registered_via, "
                "status, registered_at"
            ),
            {"st": target_status, "cid": contact_id},
        )
    ).first()
    if updated is None:
        raise RuntimeError("Failed to update vendor contact status.")

    await session.execute(
        text(
            "UPDATE public.vendors "
            "SET row_version = row_version + 1, evidence_epoch = evidence_epoch + 1 "
            "WHERE id = :vid"
        ),
        {"vid": vendor_id},
    )
    await append_audit_event(
        session,
        org_id=org_id,
        event_type="vendor.contact_status_changed",
        actor_ref=actor_ref,
        subject_type="vendor",
        subject_id=vendor_id,
        payload={
            "vendor_id": str(vendor_id),
            "contact_id": str(contact_id),
            "from_status": from_status,
            "to_status": target_status,
            "reason": reason.strip() if reason and reason.strip() else "",
        },
        request_id=request_id,
        created_at=now,
    )
    return _to_contact(updated)
