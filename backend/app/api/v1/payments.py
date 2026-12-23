"""M9 payment routes: create, list, and reconcile with CSRF + dedicated RBAC permissions."""

from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from app.api.deps import DbSession, RequestId, require_csrf, require_permission
from app.config import get_settings
from app.domain.auth import Principal
from app.erp.simulated import SimulatedErpClient
from app.services import payments as payments_svc

router = APIRouter(prefix="/payments", tags=["payments"])

PaymentReadPrincipal = Annotated[Principal, Depends(require_permission("payment.read"))]
PaymentCreatePrincipal = Annotated[Principal, Depends(require_permission("payment.create"))]
PaymentReconcilePrincipal = Annotated[Principal, Depends(require_permission("payment.reconcile"))]


def _get_erp_client(request: Request) -> SimulatedErpClient:
    client = getattr(request.app.state, "erp_client", None)
    if isinstance(client, SimulatedErpClient):
        return client
    default_client = SimulatedErpClient(allow_fault_injection=False)
    request.app.state.erp_client = default_client
    return default_client


class PaymentOut(BaseModel):
    """One payment instruction record."""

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


class CreatePaymentRequest(BaseModel):
    """Payload to create and submit an idempotent payment instruction."""

    model_config = ConfigDict(extra="forbid")

    invoice_id: UUID
    amount_paise: int = Field(gt=0)
    idempotency_key: str = Field(min_length=4, max_length=128)


class ReconcileOut(BaseModel):
    """Outcome summary for stale SENT payment reconciliation."""

    checked: int
    confirmed: int
    failed: int
    still_pending: int


@router.get("", response_model=list[PaymentOut])
async def list_payments_route(
    _principal: PaymentReadPrincipal,
    session: DbSession,
    invoice_id: UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[PaymentOut]:
    """List tenant payment instructions, optionally filtered by invoice."""
    records = await payments_svc.list_payments(session, invoice_id=invoice_id, limit=limit)
    await session.commit()
    return [PaymentOut(**r.__dict__) for r in records]


@router.post("", response_model=PaymentOut, dependencies=[Depends(require_csrf)])
async def create_payment_route(
    request: Request,
    body: CreatePaymentRequest,
    principal: PaymentCreatePrincipal,
    session: DbSession,
    request_id: RequestId,
) -> PaymentOut:
    """Create and submit a payment instruction via the simulated ERP."""
    settings = get_settings()
    cooling_off = getattr(settings, "payment_bank_change_cooling_off_hours", 24)
    record = await payments_svc.create_and_submit_payment(
        session,
        principal.org_id,
        body.invoice_id,
        amount_paise=body.amount_paise,
        idempotency_key=body.idempotency_key,
        actor_user_id=principal.user_id,
        actor_ref=f"user:{principal.user_id}",
        request_id=request_id,
        erp_client=_get_erp_client(request),
        cooling_off_hours=cooling_off,
    )
    return PaymentOut(**record.__dict__)


@router.post("/reconcile", response_model=ReconcileOut, dependencies=[Depends(require_csrf)])
async def reconcile_payments_route(
    request: Request,
    principal: PaymentReconcilePrincipal,
    session: DbSession,
    request_id: RequestId,
    timeout_seconds: Annotated[int, Query(ge=0, le=86400)] = 300,
) -> ReconcileOut:
    """Reconcile stale SENT payment instructions against the simulated ERP."""
    summary = await payments_svc.reconcile_stale_payments(
        session,
        principal.org_id,
        erp_client=_get_erp_client(request),
        timeout_seconds=timeout_seconds,
        actor_ref=f"user:{principal.user_id}",
        request_id=request_id,
    )
    return ReconcileOut(**summary.__dict__)
