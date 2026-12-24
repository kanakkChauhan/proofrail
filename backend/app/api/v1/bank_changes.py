"""M10/D-025 bank-change routes with CSRF, dedicated RBAC, and gated challenge code."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field

from app.api.deps import DbSession, RequestId, require_csrf, require_permission
from app.config import get_settings
from app.domain.auth import Principal
from app.services import bank_change as bcr_svc

router = APIRouter(prefix="/bank-changes", tags=["bank-changes"])

BankReadPrincipal = Annotated[Principal, Depends(require_permission("bank_change.read"))]
BankCreatePrincipal = Annotated[Principal, Depends(require_permission("bank_change.create"))]
BankVerifyPrincipal = Annotated[Principal, Depends(require_permission("bank_change.verify"))]
BankApplyPrincipal = Annotated[Principal, Depends(require_permission("bank_change.apply"))]
BankRejectPrincipal = Annotated[Principal, Depends(require_permission("bank_change.reject"))]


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
    """Verification session summary; challenge_code omitted unless dev_expose_challenge_code."""

    session_id: UUID
    bank_change_request_id: UUID
    channel: str
    status: str
    expires_at: datetime
    challenge_code: str | None = None


class ConfirmVerificationRequest(BaseModel):
    """Payload to confirm a verification session challenge code."""

    model_config = ConfigDict(extra="forbid")

    code: str = Field(min_length=1, max_length=64)


class ApplyBankChangeRequest(BaseModel):
    """Payload to link an approved bank-change approval and apply the bank change."""

    model_config = ConfigDict(extra="forbid")

    approval_id: UUID


class RejectBankChangeRequest(BaseModel):
    """Payload to reject, flag for fraud review, or cancel a bank-change request."""

    model_config = ConfigDict(extra="forbid")

    target_state: Literal["REJECTED", "FRAUD_REVIEW", "CANCELLED"] = "REJECTED"
    reason: str | None = Field(default=None, max_length=500)


def _to_out(r: bcr_svc.BankChangeRecord) -> BankChangeOut:
    return BankChangeOut(
        id=r.id,
        vendor_id=r.vendor_id,
        state=r.state,
        requested_last4=r.requested_last4,
        requested_ifsc=r.requested_ifsc,
        verification_session_id=r.verification_session_id,
        approval_id=r.approval_id,
        applied_at=r.applied_at,
    )


@router.get("", response_model=list[BankChangeOut])
async def list_bank_changes_route(
    _principal: BankReadPrincipal,
    session: DbSession,
    vendor_id: UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[BankChangeOut]:
    """List bank-change requests for the current tenant."""
    records = await bcr_svc.list_bank_change_requests(session, vendor_id=vendor_id, limit=limit)
    await session.commit()
    return [_to_out(r) for r in records]


@router.post("", response_model=BankChangeOut, dependencies=[Depends(require_csrf)])
async def create_bank_change_route(
    body: CreateBankChangeRequest,
    principal: BankCreatePrincipal,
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
    return _to_out(record)


@router.post(
    "/{bcr_id}/verify/start",
    response_model=StartVerificationResponse,
    response_model_exclude_none=True,
    dependencies=[Depends(require_csrf)],
)
async def start_verification_route(
    bcr_id: UUID,
    body: StartVerificationRequest,
    principal: BankVerifyPrincipal,
    session: DbSession,
    request_id: RequestId,
) -> StartVerificationResponse:
    """Start a verification session against a pre-registered vendor contact."""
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
    expose = get_settings().dev_expose_challenge_code
    return StartVerificationResponse(
        session_id=rec.id,
        bank_change_request_id=rec.bank_change_request_id,
        channel=rec.channel,
        status=rec.status,
        expires_at=rec.expires_at,
        challenge_code=code if expose else None,
    )


@router.post(
    "/verifications/{vs_id}/confirm",
    dependencies=[Depends(require_csrf)],
)
async def confirm_verification_route(
    vs_id: UUID,
    body: ConfirmVerificationRequest,
    principal: BankVerifyPrincipal,
    session: DbSession,
    request_id: RequestId,
) -> dict[str, str]:
    """Confirm a verification session challenge code."""
    rec = await bcr_svc.confirm_verification_session(
        session,
        principal.org_id,
        vs_id,
        code=body.code,
        actor_user_id=principal.user_id,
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
    principal: BankApplyPrincipal,
    session: DbSession,
    request_id: RequestId,
) -> BankChangeOut:
    """Consume a bound bank-change approval and activate the verified bank account."""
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
    return _to_out(record)


@router.post(
    "/{bcr_id}/reject",
    response_model=BankChangeOut,
    dependencies=[Depends(require_csrf)],
)
async def reject_bank_change_route(
    bcr_id: UUID,
    body: RejectBankChangeRequest,
    principal: BankRejectPrincipal,
    session: DbSession,
    request_id: RequestId,
) -> BankChangeOut:
    """Reject, flag for fraud review, or cancel a bank-change request."""
    record = await bcr_svc.reject_or_cancel_bank_change(
        session,
        principal.org_id,
        bcr_id,
        target_state=body.target_state,
        reason=body.reason,
        actor_ref=f"user:{principal.user_id}",
        request_id=request_id,
    )
    await session.commit()
    return _to_out(record)
