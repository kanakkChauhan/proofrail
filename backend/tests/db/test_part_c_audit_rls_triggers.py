"""PostgreSQL tests for M1 Part C: audit hash chain, immutability triggers, and RLS."""

from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.audit import append_audit_event, compute_audit_row_hash, verify_audit_chain
from app.db.models import (
    AuditEvent,
    Document,
    DocumentVersion,
    ExtractionRun,
    Invoice,
    InvoiceLine,
    InvoiceVersion,
    Organization,
    User,
    Vendor,
)
from app.db.session import build_engine, set_tenant_context

APPEND_ONLY_TABLES = (
    "extraction_runs",
    "invoice_versions",
    "invoice_lines",
    "audit_events",
)


async def _create_org(session: AsyncSession, prefix: str) -> Organization:
    org = Organization(name=f"Synthetic {prefix}", slug=f"{prefix}-{uuid4().hex[:8]}")
    session.add(org)
    await session.flush()
    return org


async def test_all_org_id_tables_have_rls_enabled_and_forced(db_session: AsyncSession) -> None:
    """Every table in public with an org_id column must have RLS enabled and forced."""
    stmt = text(
        """
        SELECT c.table_name, pc.relrowsecurity, pc.relforcerowsecurity
        FROM information_schema.columns AS c
        JOIN pg_namespace AS pn ON pn.nspname = c.table_schema
        JOIN pg_class AS pc ON pc.relnamespace = pn.oid AND pc.relname = c.table_name
        WHERE c.table_schema = 'public'
          AND c.column_name = 'org_id'
          AND pc.relkind = 'r'
        ORDER BY c.table_name
        """
    )
    rows = (await db_session.execute(stmt)).all()
    assert len(rows) >= 23

    missing_rls = [table_name for table_name, enabled, forced in rows if not (enabled and forced)]
    assert missing_rls == [], f"Tables with org_id missing ENABLE+FORCE RLS: {missing_rls}"


async def test_rls_cross_tenant_isolation_and_unset_org_id(db_session: AsyncSession) -> None:
    """Under proofrail_app, cross-tenant reads return nothing and unset app.org_id fails closed."""
    org_a = await _create_org(db_session, "rls-a")
    org_b = await _create_org(db_session, "rls-b")

    vendor_a = Vendor(
        org_id=org_a.id,
        code="VA-001",
        legal_name="Org A Supplier",
        status="active",
    )
    vendor_b = Vendor(
        org_id=org_b.id,
        code="VB-001",
        legal_name="Org B Supplier",
        status="active",
    )
    db_session.add_all([vendor_a, vendor_b])
    await db_session.flush()

    # Switch to non-owner, non-superuser app role for the rest of this transaction
    await db_session.execute(text("SET LOCAL ROLE proofrail_app"))

    # 1. Unset app.org_id must fail closed (0 rows)
    unset_rows = (await db_session.execute(select(Vendor))).scalars().all()
    assert unset_rows == []

    # 2. Scoped to org_a: sees only org_a's vendor
    await set_tenant_context(db_session, org_a.id)
    org_a_vendors = (await db_session.execute(select(Vendor))).scalars().all()
    assert [v.id for v in org_a_vendors] == [vendor_a.id]

    # 3. Cross-tenant INSERT while scoped to org_a must fail RLS WITH CHECK
    with pytest.raises(DBAPIError) as exc_info:
        async with db_session.begin_nested():
            db_session.add(
                Vendor(
                    org_id=org_b.id,
                    code="VB-CROSS",
                    legal_name="Cross Tenant Attempt",
                    status="active",
                )
            )
            await db_session.flush()
    assert "row-level security" in str(exc_info.value).lower()

    # 4. Scoped to org_b: sees only org_b's vendor
    await set_tenant_context(db_session, org_b.id)
    org_b_vendors = (await db_session.execute(select(Vendor))).scalars().all()
    assert [v.id for v in org_b_vendors] == [vendor_b.id]


async def test_append_only_triggers_block_update_and_delete(
    db_session: AsyncSession,
) -> None:
    """BEFORE UPDATE/DELETE triggers block mutation on all 4 append-only tables."""
    org = await _create_org(db_session, "imm")
    user = User(
        org_id=org.id,
        email=f"imm-{uuid4().hex[:6]}@synthetic.in",
        display_name="Clerk",
        password_hash="fake_argon2id_hash_placeholder",
        status="active",
    )
    vendor = Vendor(org_id=org.id, code="V-IMM", legal_name="Immutable Vendor", status="active")
    db_session.add_all([user, vendor])
    await db_session.flush()

    doc = Document(org_id=org.id, doc_type="invoice", vendor_id=vendor.id, created_by=user.id)
    db_session.add(doc)
    await db_session.flush()

    doc_ver = DocumentVersion(
        org_id=org.id,
        document_id=doc.id,
        version_no=1,
        storage_key=f"raw/{doc.id}/v1.pdf",
        sha256=uuid4().bytes + uuid4().bytes,
        size_bytes=512,
        mime="application/pdf",
        status="processed",
        uploaded_by=user.id,
    )
    db_session.add(doc_ver)
    await db_session.flush()

    now = datetime(2026, 12, 13, tzinfo=UTC)
    ext_run = ExtractionRun(
        org_id=org.id,
        document_version_id=doc_ver.id,
        schema_version="v1",
        strategy="text_layer",
        result={"ok": True},
        risk_tier="AUTO",
        status="succeeded",
        cost_micro_usd=0,
        started_at=now,
        finished_at=now,
    )
    inv = Invoice(
        org_id=org.id,
        vendor_id=vendor.id,
        invoice_number_norm="INV-IMM-001",
        fiscal_year="2026-27",
        status="RECEIVED",
        source_document_id=doc.id,
    )
    db_session.add_all([ext_run, inv])
    await db_session.flush()

    inv_ver = InvoiceVersion(
        org_id=org.id,
        invoice_id=inv.id,
        version_no=1,
        taxable_paise=10_000,
        cgst_paise=900,
        sgst_paise=900,
        igst_paise=0,
        grand_total_paise=11_800,
        reason="extraction",
        extraction_run_id=ext_run.id,
    )
    db_session.add(inv_ver)
    await db_session.flush()

    inv_line = InvoiceLine(
        org_id=org.id,
        invoice_version_id=inv_ver.id,
        line_no=1,
        description="Immutable line",
        qty=Decimal("1.000"),
        unit_price_paise=10_000,
        taxable_paise=10_000,
        tax_rate_bp=1800,
        mapping_status="none",
    )
    db_session.add(inv_line)
    await db_session.flush()

    audit_ev = await append_audit_event(
        db_session,
        org_id=org.id,
        event_type="invoice.created",
        actor_ref=f"user:{user.id}",
        subject_type="invoice",
        subject_id=inv.id,
        payload={"invoice_number": "INV-IMM-001"},
        request_id="req-imm-1",
    )

    update_statements = [
        (
            "extraction_runs",
            "UPDATE extraction_runs SET schema_version = 'v2' WHERE id = :id",
            ext_run.id,
        ),
        (
            "invoice_versions",
            "UPDATE invoice_versions SET taxable_paise = 999 WHERE id = :id",
            inv_ver.id,
        ),
        (
            "invoice_lines",
            "UPDATE invoice_lines SET description = 'tampered' WHERE id = :id",
            inv_line.id,
        ),
        (
            "audit_events",
            "UPDATE audit_events SET event_type = 'tampered' WHERE id = :id",
            audit_ev.id,
        ),
    ]
    for table, sql, row_id in update_statements:
        with pytest.raises(DBAPIError) as exc_info:
            async with db_session.begin_nested():
                await db_session.execute(text(sql), {"id": row_id})
        assert "append-only" in str(exc_info.value).lower(), f"UPDATE not blocked on {table}"

        with pytest.raises(DBAPIError) as exc_info:
            async with db_session.begin_nested():
                delete_sql = text(f"DELETE FROM {table} WHERE id = :id")
                await db_session.execute(delete_sql, {"id": row_id})
        assert "append-only" in str(exc_info.value).lower(), f"DELETE not blocked on {table}"


async def test_proofrail_app_grants_on_append_only_tables(db_session: AsyncSession) -> None:
    """proofrail_app has SELECT/INSERT but NO UPDATE/DELETE privilege on append-only tables."""
    for table in APPEND_ONLY_TABLES:
        res = (
            await db_session.execute(
                text(
                    """
                    SELECT
                        has_table_privilege('proofrail_app', :tbl, 'SELECT'),
                        has_table_privilege('proofrail_app', :tbl, 'INSERT'),
                        has_table_privilege('proofrail_app', :tbl, 'UPDATE'),
                        has_table_privilege('proofrail_app', :tbl, 'DELETE')
                    """
                ),
                {"tbl": f"public.{table}"},
            )
        ).one()
        assert res == (True, True, False, False), f"Unexpected grants on {table}: {res}"


async def test_audit_chain_append_verify_and_seq_gaps(db_session: AsyncSession) -> None:
    """Per-org chains verify cleanly even when global seq has gaps from other orgs."""
    org_a = await _create_org(db_session, "chain-a")
    org_b = await _create_org(db_session, "chain-b")

    ev_a1 = await append_audit_event(
        db_session,
        org_id=org_a.id,
        event_type="org.initialized",
        actor_ref="system",
        subject_type="organization",
        subject_id=org_a.id,
        payload={"step": 1},
        request_id="req-a-1",
    )
    await append_audit_event(
        db_session,
        org_id=org_b.id,
        event_type="org.initialized",
        actor_ref="system",
        subject_type="organization",
        subject_id=org_b.id,
        payload={"step": 1},
        request_id="req-b-1",
    )
    ev_a2 = await append_audit_event(
        db_session,
        org_id=org_a.id,
        event_type="vendor.created",
        actor_ref="user:clerk-1",
        subject_type="organization",
        subject_id=org_a.id,
        payload={"step": 2},
        request_id="req-a-2",
        caused_by_event_id=ev_a1.id,
    )

    assert ev_a2.seq > ev_a1.seq + 1  # Gap caused by org_b event

    res_a = await verify_audit_chain(db_session, org_a.id)
    assert res_a.valid is True
    assert res_a.checked_count == 2
    assert res_a.failed_seq is None

    res_b = await verify_audit_chain(db_session, org_b.id)
    assert res_b.valid is True
    assert res_b.checked_count == 1


async def test_audit_chain_verifier_detects_tampering(db_session: AsyncSession) -> None:
    """verify_audit_chain flags both row_hash tampering and broken prev_hash links."""
    org = await _create_org(db_session, "tamper")

    await append_audit_event(
        db_session,
        org_id=org.id,
        event_type="org.initialized",
        actor_ref="system",
        subject_type="organization",
        subject_id=org.id,
        payload={"n": 1},
        request_id="req-t-1",
    )
    ev2 = await append_audit_event(
        db_session,
        org_id=org.id,
        event_type="vendor.created",
        actor_ref="system",
        subject_type="organization",
        subject_id=org.id,
        payload={"n": 2},
        request_id="req-t-2",
    )

    # Case 1: Bad row_hash with valid prev_hash
    async with db_session.begin_nested() as sp1:
        bad_seq = int(
            (await db_session.execute(text("SELECT nextval('audit_events_seq_seq')"))).scalar_one()
        )
        db_session.add(
            AuditEvent(
                org_id=org.id,
                seq=bad_seq,
                event_type="payment.tampered",
                actor_ref="attacker",
                subject_type="organization",
                subject_id=org.id,
                payload={"n": 3},
                request_id="req-t-3",
                prev_hash=bytes(ev2.row_hash),
                row_hash=b"\x01" * 32,
                created_at=datetime(2026, 12, 13, 1, 0, 0, tzinfo=UTC),
            )
        )
        await db_session.flush()
        ver1 = await verify_audit_chain(db_session, org.id)
        assert ver1.valid is False
        assert ver1.failed_seq == bad_seq
        assert ver1.reason == "row_hash_mismatch"
        await sp1.rollback()

    # Case 2: Broken prev_hash link (even with a self-consistent row_hash)
    async with db_session.begin_nested() as sp2:
        bad_seq = int(
            (await db_session.execute(text("SELECT nextval('audit_events_seq_seq')"))).scalar_one()
        )
        wrong_prev = b"\x02" * 32
        ts = datetime(2026, 12, 13, 1, 5, 0, tzinfo=UTC)
        recomputed = compute_audit_row_hash(
            prev_hash=wrong_prev,
            org_id=org.id,
            seq=bad_seq,
            event_type="payment.forked",
            actor_ref="attacker",
            subject_type="organization",
            subject_id=org.id,
            payload={"n": 4},
            caused_by_event_id=None,
            request_id="req-t-4",
            created_at=ts,
        )
        db_session.add(
            AuditEvent(
                org_id=org.id,
                seq=bad_seq,
                event_type="payment.forked",
                actor_ref="attacker",
                subject_type="organization",
                subject_id=org.id,
                payload={"n": 4},
                request_id="req-t-4",
                prev_hash=wrong_prev,
                row_hash=recomputed,
                created_at=ts,
            )
        )
        await db_session.flush()
        ver2 = await verify_audit_chain(db_session, org.id)
        assert ver2.valid is False
        assert ver2.failed_seq == bad_seq
        assert ver2.reason == "prev_hash_mismatch"
        await sp2.rollback()


@pytest.mark.parametrize("table", APPEND_ONLY_TABLES)
async def test_truncate_is_blocked_by_trigger(table: str) -> None:
    """The BEFORE TRUNCATE trigger fires on each append-only table.

    Uses its own connection instead of db_session: TRUNCATE needs an ACCESS EXCLUSIVE
    lock, and Postgres refuses it while the shared session has pending trigger events.
    The transaction always rolls back when the trigger raises.
    """
    engine = build_engine()
    try:
        with pytest.raises(DBAPIError) as exc_info:
            async with engine.begin() as conn:
                await conn.execute(text(f"TRUNCATE TABLE {table} CASCADE"))
        assert "append-only" in str(exc_info.value).lower()
    finally:
        await engine.dispose()
