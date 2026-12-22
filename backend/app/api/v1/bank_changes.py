"""M9 bank-change request and verification session routes with CSRF + RBAC."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field

from app.api.deps import DbSession, RequestId, require_csrf, require_permission
from app.domain.auth import Principal
from app.services import bank_change as bcr_svc

router = APIRouter(prefix="/bank-changes", tags=["bank-changes"])

ReadPrincipal = Annotated[Principal, Depends(require_permission("invoice.read"))]
ApprovePrincipal = Annotated[Principal, Depends(require_permission("invoice.approve"))]


class BankChangeOut(BaseModel):
    """One bank-change request record."""

    id: UUID
    vendor_id: UUID
    state: str
    requested_last4: str
    requested_ifsc: str
    verification_session_id: UUID | None
    approval_id: UUID | None
    applied_at: datetime | None


class CreateBankChangeRequest(BaseModel):
    """Payload to submit a vendor bank-change request."""

    model_config = ConfigDict(extra="forbid")

    vendor_id: UUID
    account_number: str = Field(min_length=4, max_length=34)
    ifsc: str = Field(min_length=11, max_length=11)


class StartVerificationRequest(BaseModel):
    """Payload to open an out-of-band verification session."""

    model_config = ConfigDict(extra="forbid")

    channel: Literal["phone_callback", "email_otp", "dtmf_pin"] = "phone_callback"
    target_contact: str = Field(min_length=3, max_length=254)


class StartVerificationResponse(BaseModel):
    """Verification session summary plus one-time challenge code for dev/test flows."""

    session_id: UUID
    bank_change_request_id: UUID
    channel: str
    status: str
    expires_at: datetime
    challenge_code: str


class ConfirmVerificationRequest(BaseModel):
    """Payload to confirm a verification session challenge code."""

    model_config = ConfigDict(extra="forbid")

    code: str = Field(min_length=1, max_length=64)


class ApplyBankChangeRequest(BaseModel):
    """Payload to link an approved M8 approval and apply the bank change."""

    model_config = ConfigDict(extra="forbid")

    approval_id: UUID


@router.get("", response_model=list[BankChangeOut])
async def list_bank_changes_route(
    _principal: ReadPrincipal,
    session: DbSession,
    vendor_id: UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[BankChangeOut]:
    """List bank-change requests for the current tenant."""
    records = await bcr_svc.list_bank_change_requests(session, vendor_id=vendor_id, limit=limit)
    await session.commit()
    return [
        BankChangeOut(
            id=r.id,
            vendor_id=r.vendor_id,
            state=r.state,
            requested_last4=r.requested_last4,
            requested_ifsc=r.requested_ifsc,
            verification_session_id=r.verification_session_id,
            approval_id=r.approval_id,
            applied_at=r.applied_at,
        )
        for r in records
    ]


@router.post("", response_model=BankChangeOut, dependencies=[Depends(require_csrf)])
async def create_bank_change_route(
    body: CreateBankChangeRequest,
    principal: ApprovePrincipal,
    session: DbSession,
    request_id: RequestId,
) -> BankChangeOut:
    """Submit a bank-change request for a vendor."""
    record = await bcr_svc.create_bank_change_request(
        session,
        principal.org_id,
        body.vendor_id,
        account_number=body.account_number,
        ifsc=body.ifsc,
        actor_user_id=principal.user_id,
        actor_ref=f"user:{principal.user_id}",
        request_id=request_id,
    )
    await session.commit()
    return BankChangeOut(
        id=record.id,
        vendor_id=record.vendor_id,
        state=record.state,
        requested_last4=record.requested_last4,
        requested_ifsc=record.requested_ifsc,
        verification_session_id=record.verification_session_id,
        approval_id=record.approval_id,
        applied_at=record.applied_at,
    )


@router.post(
    "/{bcr_id}/verify/start",
    response_model=StartVerificationResponse,
    dependencies=[Depends(require_csrf)],
)
async def start_verification_route(
    bcr_id: UUID,
    body: StartVerificationRequest,
    principal: ApprovePrincipal,
    session: DbSession,
    request_id: RequestId,
) -> StartVerificationResponse:
    """Start a verification session for a bank-change request."""
    rec, code = await bcr_svc.start_verification_session(
        session,
        principal.org_id,
        bcr_id,
        channel=body.channel,
        target_contact=body.target_contact,
        actor_user_id=principal.user_id,
        actor_ref=f"user:{principal.user_id}",
        request_id=request_id,
    )
    await session.commit()
    return StartVerificationResponse(
        session_id=rec.id,
        bank_change_request_id=rec.bank_change_request_id,
        channel=rec.channel,
        status=rec.status,
        expires_at=rec.expires_at,
        challenge_code=code,
    )


@router.post(
    "/verifications/{vs_id}/confirm",
    dependencies=[Depends(require_csrf)],
)
async def confirm_verification_route(
    vs_id: UUID,
    body: ConfirmVerificationRequest,
    principal: ApprovePrincipal,
    session: DbSession,
    request_id: RequestId,
) -> dict[str, str]:
    """Confirm a verification session challenge code."""
    rec = await bcr_svc.confirm_verification_session(
        session,
        principal.org_id,
        vs_id,
        code=body.code,
        actor_ref=f"user:{principal.user_id}",
        request_id=request_id,
    )
    await session.commit()
    return {"session_id": str(rec.id), "status": rec.status}


@router.post(
    "/{bcr_id}/apply",
    response_model=BankChangeOut,
    dependencies=[Depends(require_csrf)],
)
async def apply_bank_change_route(
    bcr_id: UUID,
    body: ApplyBankChangeRequest,
    principal: ApprovePrincipal,
    session: DbSession,
    request_id: RequestId,
) -> BankChangeOut:
    """Link an approved M8 approval and apply the verified bank-change request."""
    record = await bcr_svc.link_approval_and_apply(
        session,
        principal.org_id,
        bcr_id,
        approval_id=body.approval_id,
        actor_user_id=principal.user_id,
        actor_ref=f"user:{principal.user_id}",
        request_id=request_id,
    )
    await session.commit()
    return BankChangeOut(
        id=record.id,
        vendor_id=record.vendor_id,
        state=record.state,
        requested_last4=record.requested_last4,
        requested_ifsc=record.requested_ifsc,
        verification_session_id=record.verification_session_id,
        approval_id=record.approval_id,
        applied_at=record.applied_at,
    )
