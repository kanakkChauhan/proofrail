"""Canonical lock-order helper to prevent deadlocks across concurrent transactions.

Frozen lock order:
organization -> vendor -> invoice -> bank_change -> approval -> payment_intent
"""

from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

LOCK_NAMESPACE = "proofrail:lock:v1"

LOCK_ORDER: tuple[str, ...] = (
    "organization",
    "vendor",
    "invoice",
    "bank_change",
    "approval",
    "payment_intent",
)


def _build_lock_keys(
    *,
    org_id: UUID | None = None,
    vendor_id: UUID | None = None,
    invoice_id: UUID | None = None,
    bank_change_id: UUID | None = None,
    approval_id: UUID | None = None,
    payment_intent_id: UUID | None = None,
) -> tuple[str, ...]:
    """Return lock keys ordered strictly by LOCK_ORDER."""
    candidates: tuple[tuple[str, UUID | None], ...] = (
        ("organization", org_id),
        ("vendor", vendor_id),
        ("invoice", invoice_id),
        ("bank_change", bank_change_id),
        ("approval", approval_id),
        ("payment_intent", payment_intent_id),
    )
    keys = tuple(
        f"{LOCK_NAMESPACE}:{entity}:{entity_id}"
        for entity, entity_id in candidates
        if entity_id is not None
    )
    if not keys:
        raise ValueError("lock_in_order requires at least one entity UUID")
    return keys


async def lock_in_order(
    session: AsyncSession,
    *,
    org_id: UUID | None = None,
    vendor_id: UUID | None = None,
    invoice_id: UUID | None = None,
    bank_change_id: UUID | None = None,
    approval_id: UUID | None = None,
    payment_intent_id: UUID | None = None,
) -> tuple[str, ...]:
    """Acquire transaction-scoped Postgres advisory locks in canonical order.

    Invariant: locks are always acquired in LOCK_ORDER and automatically released
    when the enclosing transaction commits or rolls back.
    """
    keys = _build_lock_keys(
        org_id=org_id,
        vendor_id=vendor_id,
        invoice_id=invoice_id,
        bank_change_id=bank_change_id,
        approval_id=approval_id,
        payment_intent_id=payment_intent_id,
    )
    stmt = text("SELECT pg_advisory_xact_lock(hashtextextended(:lock_key, 0))")
    for key in keys:
        await session.execute(stmt, {"lock_key": key})
    return keys
