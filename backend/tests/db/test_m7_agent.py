"""Real-Postgres DB and HTTP tests for M7 read/propose-only agent."""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import UUID, uuid4

import httpx
import pytest
from argon2 import PasswordHasher
from fastapi import FastAPI
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.fake_gateway import ScriptedAgentGateway, build_default_offline_agent_gateway
from app.api.deps import get_db_session
from app.api.errors import domain_error_handler
from app.api.v1.agent import router as agent_router
from app.api.v1.auth import router as auth_router
from app.api.v1.policies import router as policies_router
from app.config import Settings
from app.db.audit import verify_audit_chain
from app.db.models.agent import AgentProposal, AgentRun, AgentStep
from app.db.models.documents import Document, DocumentVersion, ExtractionRun
from app.db.models.identity import (
    Organization,
    Permission,
    Role,
    RolePermission,
    User,
    UserRole,
)
from app.db.models.transactions import (
    GoodsReceipt,
    GRNLine,
    Invoice,
    InvoiceLine,
    InvoiceVersion,
    POLine,
    PurchaseOrder,
)
from app.db.models.vendors import Vendor
from app.db.session import set_tenant_context
from app.domain.errors import DomainError
from app.security.passwords import PasswordService
from app.services import agent_run as agent_svc
from app.services import policies as policies_svc
from app.services.auth import AuthService

FAST = PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1)
SAMPLE = "synthetic-agent-pass"
CSRF_HEADER = "X-CSRF-Token"

POLICY_BODY = (
    "# Approval Limits\nInvoices up to INR 50,000 require one approver approval threshold.\n"
)
POLICY_RULES = {
    "approval_tiers": [
        {"min_paise": 0, "max_paise": 5_000_000, "required_role": "approver", "min_approvals": 1}
    ]
}


@dataclass
class AgentEnv:
    org_id: UUID
    other_org_id: UUID
    user_id: UUID
    slug: str
    email: str
    invoice_id: UUID
    claim_id: UUID


async def _seed_agent_env(db: AsyncSession) -> AgentEnv:
    passwords = PasswordService(FAST)
    org = Organization(name="Agent Org", slug=f"ag-{uuid4().hex[:8]}")
    other = Organization(name="Other Agent Org", slug=f"ag-other-{uuid4().hex[:8]}")
    db.add_all([org, other])
    await db.flush()

    email = f"agent-{uuid4().hex[:6]}@synthetic.invalid"
    user = User(
        org_id=org.id,
        email=email,
        display_name="Agent User",
        password_hash=passwords.hash_password(SAMPLE),
        status="active",
    )
    db.add(user)
    await db.flush()

    role_key = f"ag_role_{uuid4().hex[:8]}"
    db.add(Role(key=role_key, description="synthetic agent role"))
    await db.flush()
    for perm_name in ("agent.read", "agent.run", "agent.review", "policy.write"):
        if await db.get(Permission, perm_name) is None:
            db.add(Permission(key=perm_name, description="synthetic agent permission"))
            await db.flush()
        db.add(RolePermission(role_key=role_key, permission_key=perm_name))
    db.add(UserRole(org_id=org.id, user_id=user.id, role_key=role_key))
    await db.flush()

    vendor = Vendor(
        org_id=org.id,
        code=f"V-{uuid4().hex[:6]}",
        legal_name="Synthetic Vendor Pvt Ltd",
        status="active",
    )
    db.add(vendor)
    await db.flush()

    po = PurchaseOrder(
        org_id=org.id,
        po_number=f"PO-{uuid4().hex[:6]}",
        vendor_id=vendor.id,
        status="open",
        currency="INR",
        total_paise=100_000,
        ordered_on=date(2026, 12, 1),
    )
    db.add(po)
    await db.flush()

    po_line = POLine(
        org_id=org.id,
        po_id=po.id,
        line_no=1,
        description="Cloud credits",
        qty=Decimal("1.000"),
        unit_price_paise=100_000,
        tax_rate_bp=0,
    )
    db.add(po_line)
    await db.flush()

    grn = GoodsReceipt(
        org_id=org.id,
        grn_number=f"GRN-{uuid4().hex[:6]}",
        po_id=po.id,
        received_on=date(2026, 12, 10),
    )
    db.add(grn)
    await db.flush()
    db.add(
        GRNLine(
            org_id=org.id,
            grn_id=grn.id,
            po_line_id=po_line.id,
            qty_received=Decimal("1.000"),
        )
    )

    doc = Document(org_id=org.id, doc_type="invoice", created_by=user.id)
    db.add(doc)
    await db.flush()
    doc_ver = DocumentVersion(
        org_id=org.id,
        document_id=doc.id,
        version_no=1,
        storage_key=f"orgs/{org.id}/raw/{uuid4().hex}",
        sha256=uuid4().bytes + uuid4().bytes,
        size_bytes=512,
        mime="application/pdf",
        status="processed",
        uploaded_by=user.id,
    )
    db.add(doc_ver)
    await db.flush()

    now = datetime(2026, 12, 22, tzinfo=UTC)
    run = ExtractionRun(
        org_id=org.id,
        document_version_id=doc_ver.id,
        schema_version="v1",
        strategy="text_layer",
        result={"fields": []},
        risk_tier="AUTO",
        status="succeeded",
        cost_micro_usd=0,
        started_at=now,
        finished_at=now,
    )
    db.add(run)
    await db.flush()

    inv = Invoice(
        org_id=org.id,
        vendor_id=vendor.id,
        po_id=po.id,
        invoice_number_norm=f"INV-AG-{uuid4().hex[:6]}",
        fiscal_year="2026-27",
        status="VALIDATING",
        source_document_id=doc.id,
        evidence_epoch=1,
    )
    db.add(inv)
    await db.flush()

    inv_ver = InvoiceVersion(
        org_id=org.id,
        invoice_id=inv.id,
        version_no=1,
        taxable_paise=100_000,
        cgst_paise=0,
        sgst_paise=0,
        igst_paise=0,
        grand_total_paise=100_000,
        reason="extraction",
        extraction_run_id=run.id,
    )
    db.add(inv_ver)
    await db.flush()
    inv.current_version_id = inv_ver.id
    db.add(
        InvoiceLine(
            org_id=org.id,
            invoice_version_id=inv_ver.id,
            line_no=1,
            description="Cloud credits",
            qty=Decimal("1.000"),
            unit_price_paise=100_000,
            taxable_paise=100_000,
            tax_rate_bp=0,
            po_line_id=po_line.id,
            mapping_status="confirmed",
        )
    )
    await db.flush()

    ev_id = (
        await db.execute(
            text(
                """
                INSERT INTO public.evidence (
                    org_id, invoice_id, document_version_id, extraction_run_id,
                    field, raw_text, anchor_status, page_no, box
                )
                VALUES (
                    :org, :inv, :dv, :er,
                    'grand_total', '1000.00', 'anchored', 1, '[0.1,0.1,0.3,0.2]'::jsonb
                )
                RETURNING id
                """
            ),
            {"org": org.id, "inv": inv.id, "dv": doc_ver.id, "er": run.id},
        )
    ).scalar_one()
    claim_id = (
        await db.execute(
            text(
                """
                INSERT INTO public.claims (
                    org_id, invoice_id, evidence_id, field, value_raw,
                    anchor_status, status, evidence_epoch
                )
                VALUES (:org, :inv, :ev, 'grand_total', '1000.00', 'anchored', 'valid', 1)
                RETURNING id
                """
            ),
            {"org": org.id, "inv": inv.id, "ev": ev_id},
        )
    ).scalar_one()

    return AgentEnv(
        org_id=org.id,
        other_org_id=other.id,
        user_id=user.id,
        slug=org.slug,
        email=email,
        invoice_id=inv.id,
        claim_id=claim_id,
    )


async def test_agent_tables_rls_and_grants(db_session: AsyncSession) -> None:
    """agent_* tables isolate tenants and agent_steps is SELECT/INSERT-only."""
    env = await _seed_agent_env(db_session)
    await db_session.execute(text("SET LOCAL ROLE proofrail_app"))
    await set_tenant_context(db_session, env.org_id)

    res = await agent_svc.investigate_invoice(
        db_session,
        env.org_id,
        env.invoice_id,
        gateway=build_default_offline_agent_gateway(),
    )
    assert res.status == "completed"

    await set_tenant_context(db_session, env.other_org_id)
    assert (await db_session.execute(select(AgentRun))).scalars().all() == []
    assert (await db_session.execute(select(AgentStep))).scalars().all() == []
    assert (await db_session.execute(select(AgentProposal))).scalars().all() == []

    grants = (
        await db_session.execute(
            text(
                """
                SELECT
                    has_table_privilege('proofrail_app', 'public.agent_steps', 'SELECT'),
                    has_table_privilege('proofrail_app', 'public.agent_steps', 'INSERT'),
                    has_table_privilege('proofrail_app', 'public.agent_steps', 'UPDATE'),
                    has_table_privilege('proofrail_app', 'public.agent_steps', 'DELETE')
                """
            )
        )
    ).one()
    assert grants == (True, True, False, False)


async def test_agent_steps_triggers_block_mutation_and_truncate(
    db_session: AsyncSession,
) -> None:
    """Superuser UPDATE, DELETE, and TRUNCATE on agent_steps are blocked."""
    env = await _seed_agent_env(db_session)
    await set_tenant_context(db_session, env.org_id)
    res = await agent_svc.investigate_invoice(
        db_session,
        env.org_id,
        env.invoice_id,
        gateway=build_default_offline_agent_gateway(),
    )
    step_id = (
        await db_session.execute(
            select(AgentStep.id).where(AgentStep.agent_run_id == res.run_id).limit(1)
        )
    ).scalar_one()

    with pytest.raises(DBAPIError) as exc_upd:
        async with db_session.begin_nested():
            await db_session.execute(
                text("UPDATE public.agent_steps SET status = 'failed' WHERE id = :id"),
                {"id": step_id},
            )
    assert "append-only" in str(exc_upd.value).lower()

    with pytest.raises(DBAPIError) as exc_del:
        async with db_session.begin_nested():
            await db_session.execute(
                text("DELETE FROM public.agent_steps WHERE id = :id"),
                {"id": step_id},
            )
    assert "append-only" in str(exc_del.value).lower()

    with pytest.raises(DBAPIError) as exc_trunc:
        async with db_session.begin_nested():
            await db_session.execute(text("TRUNCATE TABLE public.agent_steps CASCADE"))
    assert "append-only" in str(exc_trunc.value).lower()


async def test_agent_investigation_grounds_policy_and_never_mutates_invoice(
    db_session: AsyncSession,
) -> None:
    """Offline agent cites real anchored claim + policy ref and leaves invoice status intact."""
    env = await _seed_agent_env(db_session)
    await db_session.execute(text("SET LOCAL ROLE proofrail_app"))
    await set_tenant_context(db_session, env.org_id)

    await policies_svc.publish_policy_document(
        db_session,
        env.org_id,
        code="AP-AG",
        title="Agent Policy",
        body_text=POLICY_BODY,
        rules_json=POLICY_RULES,
    )
    res = await agent_svc.investigate_invoice(
        db_session,
        env.org_id,
        env.invoice_id,
        gateway=build_default_offline_agent_gateway(),
    )
    assert res.status == "completed"
    assert res.proposal_status == "proposed"
    assert res.guard_status == "verified_grounded"
    assert str(env.claim_id) in res.cited_claim_ids
    assert any("AP-AG v1" in pref for pref in res.cited_policy_refs)

    inv_status = (
        await db_session.execute(select(Invoice.status).where(Invoice.id == env.invoice_id))
    ).scalar_one()
    assert inv_status == "VALIDATING"
    assert (await verify_audit_chain(db_session, env.org_id)).valid


async def test_agent_blocks_ungrounded_citation_and_disallowed_tool(
    db_session: AsyncSession,
) -> None:
    """Fabricated citations become blocked_ungrounded and write tools are refused."""
    env = await _seed_agent_env(db_session)
    await db_session.execute(text("SET LOCAL ROLE proofrail_app"))
    await set_tenant_context(db_session, env.org_id)

    bad_tool_gw = ScriptedAgentGateway(
        responses=[{"action": "tool_call", "tool_name": "update_vendor_bank", "args": {}}]
    )
    res_tool = await agent_svc.investigate_invoice(
        db_session,
        env.org_id,
        env.invoice_id,
        gateway=bad_tool_gw,
    )
    assert res_tool.status == "failed"
    assert res_tool.error_code == "TOOL_NOT_ALLOWED"
    assert res_tool.proposal_id is None

    bad_cite_gw = ScriptedAgentGateway(
        responses=[
            {
                "action": "propose",
                "proposal": {
                    "proposal_type": "recommend_ready_for_payment",
                    "summary": "Claiming match with fake citation.",
                    "rationale": "Hallucinated claim id.",
                    "cited_claim_ids": [str(uuid4())],
                    "cited_policy_refs": [],
                },
            }
        ]
    )
    res_cite = await agent_svc.investigate_invoice(
        db_session,
        env.org_id,
        env.invoice_id,
        gateway=bad_cite_gw,
    )
    assert res_cite.status == "completed"
    assert res_cite.proposal_status == "blocked_ungrounded"
    assert res_cite.guard_status == "blocked_ungrounded"


async def test_agent_http_routes_csrf_investigate_and_stale_review(
    db_session: AsyncSession,
) -> None:
    """HTTP routes enforce CSRF, return grounded proposal, and block stale-epoch review."""
    env = await _seed_agent_env(db_session)
    await db_session.execute(text("SET LOCAL ROLE proofrail_app"))

    app = FastAPI()
    app.add_exception_handler(DomainError, domain_error_handler)
    app.include_router(auth_router, prefix="/api/v1")
    app.include_router(policies_router, prefix="/api/v1")
    app.include_router(agent_router, prefix="/api/v1")

    async def override_db() -> AsyncIterator[AsyncSession]:
        yield db_session

    app.dependency_overrides[get_db_session] = override_db
    app.state.auth_service = AuthService(Settings(), PasswordService(FAST))

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        login = await client.post(
            "/api/v1/auth/login",
            json={"org_slug": env.slug, "email": env.email, "password": SAMPLE},
        )
        assert login.status_code == 200
        cookie = {"Cookie": login.headers.get_list("set-cookie")[0].split(";", 1)[0]}
        csrf = str(login.json()["csrf_token"])
        headers = {**cookie, CSRF_HEADER: csrf}

        no_csrf = await client.post(
            f"/api/v1/agent/invoices/{env.invoice_id}/investigate",
            headers=cookie,
        )
        assert no_csrf.status_code == 403

        await client.post(
            "/api/v1/policies",
            headers=headers,
            json={
                "code": "AP-HTTP-AG",
                "title": "HTTP Agent Policy",
                "body_text": POLICY_BODY,
                "rules_json": POLICY_RULES,
            },
        )

        inv_resp = await client.post(
            f"/api/v1/agent/invoices/{env.invoice_id}/investigate",
            headers=headers,
        )
        assert inv_resp.status_code == 201
        data = inv_resp.json()
        assert data["status"] == "completed"
        assert data["proposal_status"] == "proposed"
        run_id = data["run_id"]
        prop_id = data["proposal_id"]

        run_detail = await client.get(f"/api/v1/agent/runs/{run_id}", headers=cookie)
        assert run_detail.status_code == 200
        assert len(run_detail.json()["steps"]) >= 3

        listed = await client.get(
            f"/api/v1/agent/invoices/{env.invoice_id}/proposals",
            headers=cookie,
        )
        assert listed.status_code == 200
        assert any(p["id"] == prop_id for p in listed.json())

        # Approve proposal -> records human sign-off; invoice stays VALIDATING
        reviewed = await client.post(
            f"/api/v1/agent/proposals/{prop_id}/review",
            headers=headers,
            json={"decision": "approve", "review_note": "Checked evidence."},
        )
        assert reviewed.status_code == 200
        assert reviewed.json()["status"] == "approved"

        # Second review on same proposal fails closed
        again = await client.post(
            f"/api/v1/agent/proposals/{prop_id}/review",
            headers=headers,
            json={"decision": "reject"},
        )
        assert 400 <= again.status_code < 500

        # New run + stale evidence_epoch blocks approval
        inv_resp2 = await client.post(
            f"/api/v1/agent/invoices/{env.invoice_id}/investigate",
            headers=headers,
        )
        assert inv_resp2.status_code == 201
        prop_id2 = inv_resp2.json()["proposal_id"]

        await set_tenant_context(db_session, env.org_id)
        await db_session.execute(
            text("UPDATE public.invoices SET evidence_epoch = evidence_epoch + 1 WHERE id = :id"),
            {"id": env.invoice_id},
        )
        stale_review = await client.post(
            f"/api/v1/agent/proposals/{prop_id2}/review",
            headers=headers,
            json={"decision": "approve"},
        )
        assert 400 <= stale_review.status_code < 500
