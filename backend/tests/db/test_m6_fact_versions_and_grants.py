"""Real-Postgres tests for fact_versions RLS/triggers, deferred FKs, and invoices column grants."""

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import Range
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    BankChangeRequest,
    Document,
    FactVersion,
    Invoice,
    Organization,
    User,
    Vendor,
    VendorBankAccount,
)
from app.db.session import build_engine, set_tenant_context


async def _org(db: AsyncSession, prefix: str) -> Organization:
    org = Organization(name=f"Org {prefix}", slug=f"{prefix}-{uuid4().hex[:8]}")
    db.add(org)
    await db.flush()
    return org


async def test_fact_versions_rls_isolates_tenants_and_grants_are_append_only(
    db_session: AsyncSession,
) -> None:
    """fact_versions enforces tenant isolation and SELECT/INSERT-only grants."""
    org_a = await _org(db_session, "fv-a")
    org_b = await _org(db_session, "fv-b")

    fv_a = FactVersion(
        org_id=org_a.id,
        entity_type="vendor",
        entity_id=uuid4(),
        fact_key="bank_account",
        version_no=1,
        value_json={"last4": "1111"},
        status="verified",
    )
    fv_b = FactVersion(
        org_id=org_b.id,
        entity_type="vendor",
        entity_id=uuid4(),
        fact_key="bank_account",
        version_no=1,
        value_json={"last4": "2222"},
        status="verified",
    )
    db_session.add_all([fv_a, fv_b])
    await db_session.flush()

    grants = (
        await db_session.execute(
            text(
                """
                SELECT
                    has_table_privilege('proofrail_app', 'public.fact_versions', 'SELECT'),
                    has_table_privilege('proofrail_app', 'public.fact_versions', 'INSERT'),
                    has_table_privilege('proofrail_app', 'public.fact_versions', 'UPDATE'),
                    has_table_privilege('proofrail_app', 'public.fact_versions', 'DELETE')
                """
            )
        )
    ).one()
    assert grants == (True, True, False, False)

    await db_session.execute(text("SET LOCAL ROLE proofrail_app"))
    assert (await db_session.execute(select(FactVersion))).scalars().all() == []

    await set_tenant_context(db_session, org_a.id)
    visible = (await db_session.execute(select(FactVersion))).scalars().all()
    assert [row.id for row in visible] == [fv_a.id]


async def test_fact_versions_blocks_update_and_delete(db_session: AsyncSession) -> None:
    """BEFORE UPDATE OR DELETE trigger blocks mutations on fact_versions."""
    org = await _org(db_session, "fv-imm")
    fv = FactVersion(
        org_id=org.id,
        entity_type="vendor",
        entity_id=uuid4(),
        fact_key="gstin",
        version_no=1,
        value_json={"gstin": "27AAPFU0939F1ZV"},
        status="verified",
    )
    db_session.add(fv)
    await db_session.flush()

    with pytest.raises(DBAPIError) as exc_upd:
        async with db_session.begin_nested():
            await db_session.execute(
                text("UPDATE fact_versions SET status = 'revoked' WHERE id = :id"),
                {"id": fv.id},
            )
    assert "append-only" in str(exc_upd.value).lower()

    with pytest.raises(DBAPIError) as exc_del:
        async with db_session.begin_nested():
            await db_session.execute(
                text("DELETE FROM fact_versions WHERE id = :id"),
                {"id": fv.id},
            )
    assert "append-only" in str(exc_del.value).lower()


async def test_fact_versions_blocks_truncate() -> None:
    """BEFORE TRUNCATE trigger fires on fact_versions on an isolated connection."""
    engine = build_engine()
    try:
        with pytest.raises(DBAPIError) as exc_info:
            async with engine.begin() as conn:
                await conn.execute(text("TRUNCATE TABLE public.fact_versions CASCADE"))
        assert "append-only" in str(exc_info.value).lower()
    finally:
        await engine.dispose()


async def test_deferred_vendor_and_bank_change_fks_reject_unknown_fact_version(
    db_session: AsyncSession,
) -> None:
    """vendor_bank_accounts and bank_change_requests reject unknown fact_version IDs."""
    org = await _org(db_session, "fv-fk")
    vendor = Vendor(org_id=org.id, code="V-FK", legal_name="FK Vendor", status="active")
    db_session.add(vendor)
    await db_session.flush()

    t1 = datetime(2026, 1, 1, tzinfo=UTC)
    t2 = datetime(2026, 12, 31, tzinfo=UTC)
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            db_session.add(
                VendorBankAccount(
                    org_id=org.id,
                    vendor_id=vendor.id,
                    account_enc=b"enc",
                    account_hmac=b"hmac",
                    account_last4="9999",
                    ifsc="TEST0000001",
                    valid_during=Range(t1, t2, bounds="[)"),
                    is_primary=True,
                    fact_version_id=uuid4(),
                    status="active",
                )
            )
            await db_session.flush()

    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            db_session.add(
                BankChangeRequest(
                    org_id=org.id,
                    vendor_id=vendor.id,
                    requested_account_enc=b"enc",
                    requested_account_hmac=b"hmac",
                    requested_last4="9999",
                    requested_ifsc="TEST0000001",
                    claim_fact_version_id=uuid4(),
                    state="SUBMITTED",
                )
            )
            await db_session.flush()


async def test_invoices_update_grants_are_column_scoped(db_session: AsyncSession) -> None:
    """proofrail_app may UPDATE mutable invoice columns, never immutable identity columns."""
    org = await _org(db_session, "inv-col")
    user = User(
        org_id=org.id,
        email=f"invcol-{uuid4().hex[:6]}@synthetic.invalid",
        display_name="Clerk",
        password_hash="fake_hash",
        status="active",
    )
    db_session.add(user)
    await db_session.flush()

    doc = Document(org_id=org.id, doc_type="invoice", created_by=user.id)
    db_session.add(doc)
    await db_session.flush()

    inv = Invoice(
        org_id=org.id,
        invoice_number_norm="INV-COL-001",
        fiscal_year="2026-27",
        status="RECEIVED",
        source_document_id=doc.id,
    )
    db_session.add(inv)
    await db_session.flush()

    await db_session.execute(text("SET LOCAL ROLE proofrail_app"))
    await set_tenant_context(db_session, org.id)

    await db_session.execute(
        text(
            "UPDATE public.invoices "
            "SET status = 'VALIDATING', row_version = row_version + 1 "
            "WHERE id = :id"
        ),
        {"id": inv.id},
    )

    for col, val in (
        ("invoice_number_norm", "TAMPERED"),
        ("fiscal_year", "2099-00"),
    ):
        with pytest.raises(DBAPIError) as exc_info:
            async with db_session.begin_nested():
                await db_session.execute(
                    text(f"UPDATE public.invoices SET {col} = :val WHERE id = :id"),
                    {"val": val, "id": inv.id},
                )
        assert "permission denied" in str(exc_info.value).lower()
