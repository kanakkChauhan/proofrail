"""M11 tamper-evident provenance ledger and evidence pack routes."""

from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel

from app.api.deps import DbSession, RequestId, require_csrf, require_permission
from app.domain.auth import Principal
from app.services import ledger as ledger_svc

router = APIRouter(prefix="/ledger", tags=["ledger"])

LedgerReadPrincipal = Annotated[Principal, Depends(require_permission("ledger.read"))]
LedgerExportPrincipal = Annotated[Principal, Depends(require_permission("ledger.export"))]


class EvidencePackSummaryOut(BaseModel):
    """Metadata summary for one sealed evidence pack."""

    id: UUID
    invoice_id: UUID
    evidence_epoch: int
    pack_version: str
    pack_sha256_hex: str
    audit_chain_valid: bool
    created_at: datetime


class EvidencePackDetailOut(EvidencePackSummaryOut):
    """Full sealed evidence pack including canonical JSON payload."""

    pack_json: dict[str, Any]


class EvidencePackVerifyOut(BaseModel):
    """Offline hash and invariant verification result."""

    pack_id: UUID
    valid: bool
    stored_sha256_hex: str
    computed_sha256_hex: str
    reason: str | None = None


def _to_summary(r: ledger_svc.EvidencePackRecord) -> EvidencePackSummaryOut:
    return EvidencePackSummaryOut(
        id=r.id,
        invoice_id=r.invoice_id,
        evidence_epoch=r.evidence_epoch,
        pack_version=r.pack_version,
        pack_sha256_hex=r.pack_sha256_hex,
        audit_chain_valid=r.audit_chain_valid,
        created_at=r.created_at,
    )


@router.get("/packs", response_model=list[EvidencePackSummaryOut])
async def list_packs_route(
    _principal: LedgerReadPrincipal,
    session: DbSession,
    invoice_id: UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[EvidencePackSummaryOut]:
    """List sealed evidence packs for the tenant, optionally filtered by invoice."""
    records = await ledger_svc.list_evidence_packs(session, invoice_id=invoice_id, limit=limit)
    await session.commit()
    return [_to_summary(r) for r in records]


@router.get("/packs/{pack_id}", response_model=EvidencePackDetailOut)
async def get_pack_route(
    pack_id: UUID,
    _principal: LedgerReadPrincipal,
    session: DbSession,
) -> EvidencePackDetailOut:
    """Return one sealed evidence pack including its canonical JSON payload."""
    rec = await ledger_svc.get_evidence_pack(session, pack_id)
    await session.commit()
    return EvidencePackDetailOut(
        id=rec.id,
        invoice_id=rec.invoice_id,
        evidence_epoch=rec.evidence_epoch,
        pack_version=rec.pack_version,
        pack_sha256_hex=rec.pack_sha256_hex,
        audit_chain_valid=rec.audit_chain_valid,
        created_at=rec.created_at,
        pack_json=rec.pack_json,
    )


@router.post(
    "/invoices/{invoice_id}/seal",
    response_model=EvidencePackSummaryOut,
    dependencies=[Depends(require_csrf)],
)
async def seal_pack_route(
    invoice_id: UUID,
    principal: LedgerExportPrincipal,
    session: DbSession,
    request_id: RequestId,
) -> EvidencePackSummaryOut:
    """Seal an immutable SHA-256 evidence pack for an invoice."""
    rec = await ledger_svc.seal_invoice_evidence_pack(
        session,
        principal.org_id,
        invoice_id,
        actor_user_id=principal.user_id,
        actor_ref=f"user:{principal.user_id}",
        request_id=request_id,
    )
    await session.commit()
    return _to_summary(rec)


@router.post(
    "/packs/{pack_id}/verify",
    response_model=EvidencePackVerifyOut,
    dependencies=[Depends(require_csrf)],
)
async def verify_pack_route(
    pack_id: UUID,
    _principal: LedgerReadPrincipal,
    session: DbSession,
) -> EvidencePackVerifyOut:
    """Recompute and verify a stored evidence pack's SHA-256 seal and invariants."""
    rec, ver = await ledger_svc.verify_stored_evidence_pack(session, pack_id)
    await session.commit()
    return EvidencePackVerifyOut(
        pack_id=rec.id,
        valid=ver.valid,
        stored_sha256_hex=rec.pack_sha256_hex,
        computed_sha256_hex=ver.computed_sha256_hex,
        reason=ver.reason,
    )
