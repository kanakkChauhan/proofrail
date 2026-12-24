"""M12 vendor master and pre-registered contact management routes."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field

from app.api.deps import DbSession, RequestId, require_csrf, require_permission
from app.domain.auth import Principal
from app.services import vendors as vendors_svc

router = APIRouter(prefix="/vendors", tags=["vendors"])

VendorReadPrincipal = Annotated[Principal, Depends(require_permission("vendor.read"))]
VendorManagePrincipal = Annotated[Principal, Depends(require_permission("vendor.manage"))]


class VendorSummaryOut(BaseModel):
    """Vendor header with active contact count and masked primary bank info."""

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


class VendorContactOut(BaseModel):
    """Pre-registered vendor contact point."""

    id: UUID
    vendor_id: UUID
    kind: str
    value: str
    label: str | None
    registered_via: str
    status: str
    registered_at: datetime


class MaskedBankAccountOut(BaseModel):
    """Masked trusted bank account summary (ciphertext never returned)."""

    id: UUID
    account_last4: str
    ifsc: str
    bank_name: str | None
    is_primary: bool
    status: str
    fact_version_id: UUID


class VendorDetailOut(BaseModel):
    """Vendor detail with contacts and masked bank accounts."""

    vendor: VendorSummaryOut
    contacts: list[VendorContactOut]
    bank_accounts: list[MaskedBankAccountOut]


class CreateVendorRequest(BaseModel):
    """Payload to register a new vendor."""

    model_config = ConfigDict(extra="forbid")

    code: str = Field(min_length=2, max_length=32)
    legal_name: str = Field(min_length=2, max_length=200)
    trade_name: str | None = Field(default=None, max_length=200)
    gstin: str | None = Field(default=None, min_length=15, max_length=15)
    pan: str | None = Field(default=None, min_length=10, max_length=10)
    state_code: str | None = Field(default=None, min_length=2, max_length=2)


class UpdateVendorStatusRequest(BaseModel):
    """Payload to change a vendor's lifecycle status."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["active", "on_hold", "blocked"]
    reason: str | None = Field(default=None, max_length=500)


class RegisterContactRequest(BaseModel):
    """Payload to register an active pre-registered vendor contact."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["phone", "email"]
    value: str = Field(min_length=3, max_length=254)
    label: str | None = Field(default=None, max_length=100)
    registered_via: Literal["onboarding", "verified_change", "seed"] = "onboarding"


class UpdateContactStatusRequest(BaseModel):
    """Payload to freeze, reactivate, or supersede a vendor contact."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["active", "frozen", "superseded"]
    reason: str | None = Field(default=None, max_length=500)


def _to_summary(r: vendors_svc.VendorSummaryRecord) -> VendorSummaryOut:
    return VendorSummaryOut(
        id=r.id,
        code=r.code,
        legal_name=r.legal_name,
        trade_name=r.trade_name,
        gstin=r.gstin,
        pan=r.pan,
        state_code=r.state_code,
        status=r.status,
        row_version=r.row_version,
        evidence_epoch=r.evidence_epoch,
        active_contact_count=r.active_contact_count,
        primary_ifsc=r.primary_ifsc,
        primary_last4=r.primary_last4,
    )


def _to_contact(c: vendors_svc.VendorContactRecord) -> VendorContactOut:
    return VendorContactOut(
        id=c.id,
        vendor_id=c.vendor_id,
        kind=c.kind,
        value=c.value,
        label=c.label,
        registered_via=c.registered_via,
        status=c.status,
        registered_at=c.registered_at,
    )


@router.get("", response_model=list[VendorSummaryOut])
async def list_vendors_route(
    _principal: VendorReadPrincipal,
    session: DbSession,
    status: Literal["active", "on_hold", "blocked"] | None = None,
    q: str | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[VendorSummaryOut]:
    """List tenant vendors under RLS."""
    records = await vendors_svc.list_vendors(session, status=status, q=q, limit=limit)
    await session.commit()
    return [_to_summary(r) for r in records]


@router.get("/{vendor_id}", response_model=VendorDetailOut)
async def get_vendor_route(
    vendor_id: UUID,
    _principal: VendorReadPrincipal,
    session: DbSession,
) -> VendorDetailOut:
    """Get one vendor with its pre-registered contacts and masked bank accounts."""
    detail = await vendors_svc.get_vendor_detail(session, vendor_id)
    await session.commit()
    return VendorDetailOut(
        vendor=_to_summary(detail.vendor),
        contacts=[_to_contact(c) for c in detail.contacts],
        bank_accounts=[
            MaskedBankAccountOut(
                id=b.id,
                account_last4=b.account_last4,
                ifsc=b.ifsc,
                bank_name=b.bank_name,
                is_primary=b.is_primary,
                status=b.status,
                fact_version_id=b.fact_version_id,
            )
            for b in detail.bank_accounts
        ],
    )


@router.post("", response_model=VendorSummaryOut, dependencies=[Depends(require_csrf)])
async def create_vendor_route(
    body: CreateVendorRequest,
    principal: VendorManagePrincipal,
    session: DbSession,
    request_id: RequestId,
) -> VendorSummaryOut:
    """Create a new active vendor."""
    rec = await vendors_svc.create_vendor(
        session,
        principal.org_id,
        code=body.code,
        legal_name=body.legal_name,
        trade_name=body.trade_name,
        gstin=body.gstin,
        pan=body.pan,
        state_code=body.state_code,
        actor_ref=f"user:{principal.user_id}",
        request_id=request_id,
    )
    await session.commit()
    return _to_summary(rec)


@router.post(
    "/{vendor_id}/status",
    response_model=VendorSummaryOut,
    dependencies=[Depends(require_csrf)],
)
async def update_vendor_status_route(
    vendor_id: UUID,
    body: UpdateVendorStatusRequest,
    principal: VendorManagePrincipal,
    session: DbSession,
    request_id: RequestId,
) -> VendorSummaryOut:
    """Transition a vendor between active, on_hold, and blocked."""
    rec = await vendors_svc.update_vendor_status(
        session,
        principal.org_id,
        vendor_id,
        target_status=body.status,
        reason=body.reason,
        actor_ref=f"user:{principal.user_id}",
        request_id=request_id,
    )
    await session.commit()
    return _to_summary(rec)


@router.post(
    "/{vendor_id}/contacts",
    response_model=VendorContactOut,
    dependencies=[Depends(require_csrf)],
)
async def register_contact_route(
    vendor_id: UUID,
    body: RegisterContactRequest,
    principal: VendorManagePrincipal,
    session: DbSession,
    request_id: RequestId,
) -> VendorContactOut:
    """Register an active pre-registered phone or email contact for a vendor."""
    rec = await vendors_svc.register_vendor_contact(
        session,
        principal.org_id,
        vendor_id,
        kind=body.kind,
        value=body.value,
        label=body.label,
        registered_via=body.registered_via,
        actor_user_id=principal.user_id,
        actor_ref=f"user:{principal.user_id}",
        request_id=request_id,
    )
    await session.commit()
    return _to_contact(rec)


@router.post(
    "/{vendor_id}/contacts/{contact_id}/status",
    response_model=VendorContactOut,
    dependencies=[Depends(require_csrf)],
)
async def update_contact_status_route(
    vendor_id: UUID,
    contact_id: UUID,
    body: UpdateContactStatusRequest,
    principal: VendorManagePrincipal,
    session: DbSession,
    request_id: RequestId,
) -> VendorContactOut:
    """Freeze, reactivate, or permanently supersede a vendor contact."""
    rec = await vendors_svc.update_vendor_contact_status(
        session,
        principal.org_id,
        vendor_id,
        contact_id,
        target_status=body.status,
        reason=body.reason,
        actor_ref=f"user:{principal.user_id}",
        request_id=request_id,
    )
    await session.commit()
    return _to_contact(rec)
