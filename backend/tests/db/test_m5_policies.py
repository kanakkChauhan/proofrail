"""Real-Postgres DB & HTTP tests for M5 policy retrieval, RLS, triggers, and policy claims."""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID, uuid4

import httpx
import pytest
from argon2 import PasswordHasher
from fastapi import FastAPI
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db_session
from app.api.errors import domain_error_handler
from app.api.v1.auth import router as auth_router
from app.api.v1.invoices import router as invoices_router
from app.api.v1.policies import router as policies_router
from app.config import Settings
from app.db.audit import verify_audit_chain
from app.db.models.documents import Document, DocumentVersion, ExtractionRun
from app.db.models.identity import (
    Organization,
    Permission,
    Role,
    RolePermission,
    User,
    UserRole,
)
from app.db.models.policies import PolicyChunk, PolicyDocument
from app.db.models.transactions import Invoice, InvoiceVersion
from app.db.session import set_tenant_context
from app.domain.errors import DomainError, PolicyMissingError
from app.security.passwords import PasswordService
from app.services import guard_run
from app.services import policies as policies_svc
from app.services.auth import AuthService

FAST = PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1)
SAMPLE = "synthetic-policy-pass"
CSRF_HEADER = "X-CSRF-Token"

POLICY_BODY = (
    "# Approval Limits\n"
    "Invoices up to INR 50,000 require one approver approval threshold.\n\n"
    "Invoices above INR 50,000 require controller approval and GSTIN verification.\n\n"
    "## Vendor Bank Details\n"
    "Beneficiary IFSC and account changes require out-of-band keypad confirmation.\n"
)

POLICY_RULES = {
    "approval_tiers": [
        {"min_paise": 0, "max_paise": 5_000_000, "required_role": "approver", "min_approvals": 1},
        {
            "min_paise": 5_000_001,
            "max_paise": None,
            "required_role": "controller",
            "min_approvals": 1,
        },
    ]
}


@dataclass
class PolicyEnv:
    org_id: UUID
    other_org_id: UUID
    user_id: UUID
    slug: str
    email: str
    invoice_id: UUID


async def _seed_policy_env(
    db: AsyncSession,
    *,
    grand_total_paise: int = 10_000_000,
) -> PolicyEnv:
    passwords = PasswordService(FAST)
    org = Organization(name="Policy Org", slug=f"pol-{uuid4().hex[:8]}")
    other_org = Organization(name="Other Policy Org", slug=f"pol-other-{uuid4().hex[:8]}")
    db.add_all([org, other_org])
    await db.flush()

    email = f"pol-{uuid4().hex[:6]}@synthetic.invalid"
    user = User(
        org_id=org.id,
        email=email,
        display_name="Policy User",
        password_hash=passwords.hash_password(SAMPLE),
        status="active",
    )
    db.add(user)
    await db.flush()

    role_key = f"pol_role_{uuid4().hex[:8]}"
    db.add(Role(key=role_key, description="synthetic policy role"))
    await db.flush()
    for perm_name in ("policy.read", "policy.write", "policy.evaluate"):
        if await db.get(Permission, perm_name) is None:
            db.add(Permission(key=perm_name, description="synthetic policy permission"))
            await db.flush()
        db.add(RolePermission(role_key=role_key, permission_key=perm_name))
    db.add(UserRole(org_id=org.id, user_id=user.id, role_key=role_key))
    await db.flush()

    doc = Document(org_id=org.id, doc_type="invoice", created_by=user.id)
    db.add(doc)
    await db.flush()

    doc_ver = DocumentVersion(
        org_id=org.id,
        document_id=doc.id,
        version_no=1,
        storage_key=f"orgs/{org.id}/raw/{uuid4().hex}",
        sha256=uuid4().bytes + uuid4().bytes,
        size_bytes=256,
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
        invoice_number_norm=f"INV-POL-{uuid4().hex[:6]}",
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
        taxable_paise=grand_total_paise,
        cgst_paise=0,
        sgst_paise=0,
        igst_paise=0,
        grand_total_paise=grand_total_paise,
        reason="extraction",
        extraction_run_id=run.id,
    )
    db.add(inv_ver)
    await db.flush()
    inv.current_version_id = inv_ver.id
    await db.flush()

    return PolicyEnv(
        org_id=org.id,
        other_org_id=other_org.id,
        user_id=user.id,
        slug=org.slug,
        email=email,
        invoice_id=inv.id,
    )


async def test_policy_chunks_are_append_only_and_rls_isolated(db_session: AsyncSession) -> None:
    """policy_chunks blocks UPDATE/DELETE/TRUNCATE and isolates tenants under proofrail_app."""
    env = await _seed_policy_env(db_session)
    await db_session.execute(text("SET LOCAL ROLE proofrail_app"))
    await set_tenant_context(db_session, env.org_id)

    pub = await policies_svc.publish_policy_document(
        db_session,
        env.org_id,
        code="AP-LIMITS",
        title="AP Approval Limits",
        body_text=POLICY_BODY,
        rules_json=POLICY_RULES,
    )
    assert pub.created is True
    assert pub.chunk_count == 3

    # Idempotent re-publish with identical content/rules returns existing doc
    again = await policies_svc.publish_policy_document(
        db_session,
        env.org_id,
        code="AP-LIMITS",
        title="AP Approval Limits",
        body_text=POLICY_BODY,
        rules_json=POLICY_RULES,
    )
    assert again.created is False
    assert again.document.id == pub.document.id

    # Cross-tenant isolation: other org sees zero policy documents and chunks
    await set_tenant_context(db_session, env.other_org_id)
    assert (await db_session.execute(select(PolicyDocument))).scalars().all() == []
    assert (await db_session.execute(select(PolicyChunk))).scalars().all() == []

    # Append-only privileges on policy_chunks
    grants = (
        await db_session.execute(
            text(
                """
                SELECT
                    has_table_privilege('proofrail_app', 'public.policy_chunks', 'SELECT'),
                    has_table_privilege('proofrail_app', 'public.policy_chunks', 'INSERT'),
                    has_table_privilege('proofrail_app', 'public.policy_chunks', 'UPDATE'),
                    has_table_privilege('proofrail_app', 'public.policy_chunks', 'DELETE')
                """
            )
        )
    ).one()
    assert grants == (True, True, False, False)


async def test_policy_chunks_triggers_block_mutation_and_truncate(
    db_session: AsyncSession,
) -> None:
    """Superuser UPDATE/DELETE/TRUNCATE on policy_chunks are blocked by triggers."""
    env = await _seed_policy_env(db_session)
    await set_tenant_context(db_session, env.org_id)
    pub = await policies_svc.publish_policy_document(
        db_session,
        env.org_id,
        code="AP-IMM",
        title="Immutable Policy",
        body_text=POLICY_BODY,
        rules_json=POLICY_RULES,
    )
    chunk_id = (
        await db_session.execute(
            select(PolicyChunk.id).where(PolicyChunk.policy_document_id == pub.document.id).limit(1)
        )
    ).scalar_one()

    with pytest.raises(DBAPIError) as exc_upd:
        async with db_session.begin_nested():
            await db_session.execute(
                text("UPDATE policy_chunks SET content = 'tampered' WHERE id = :id"),
                {"id": chunk_id},
            )
    assert "append-only" in str(exc_upd.value).lower()

    with pytest.raises(DBAPIError) as exc_del:
        async with db_session.begin_nested():
            await db_session.execute(
                text("DELETE FROM policy_chunks WHERE id = :id"),
                {"id": chunk_id},
            )
    assert "append-only" in str(exc_del.value).lower()

    with pytest.raises(DBAPIError) as exc_trunc:
        async with db_session.begin_nested():
            await db_session.execute(text("TRUNCATE TABLE public.policy_chunks CASCADE"))
    assert "append-only" in str(exc_trunc.value).lower()


async def test_hybrid_fts_and_trigram_retrieval_and_supersession(
    db_session: AsyncSession,
) -> None:
    """FTS and pg_trgm typo queries return active citations only after supersession."""
    env = await _seed_policy_env(db_session)
    await db_session.execute(text("SET LOCAL ROLE proofrail_app"))
    await set_tenant_context(db_session, env.org_id)

    v1 = await policies_svc.publish_policy_document(
        db_session,
        env.org_id,
        code="AP-MAIN",
        title="AP Policy v1",
        body_text=POLICY_BODY,
        rules_json=POLICY_RULES,
    )
    assert v1.document.version_no == 1

    # Full-text search hit
    fts_hits = await policies_svc.search_policies(db_session, query="controller approval GSTIN")
    assert len(fts_hits) >= 1
    assert "AP-MAIN v1" in fts_hits[0].citation_ref

    # pg_trgm fuzzy/typo hit ("keypad confrmation" misspelled)
    trgm_hits = await policies_svc.search_policies(db_session, query="keypad confrmation")
    assert len(trgm_hits) >= 1
    assert "Vendor Bank Details" in trgm_hits[0].section_heading

    # Publishing v2 supersedes v1; retrieval must return v2 only
    v2 = await policies_svc.publish_policy_document(
        db_session,
        env.org_id,
        code="AP-MAIN",
        title="AP Policy v2",
        body_text=POLICY_BODY + "\nUpdated fiscal year policy.\n",
        rules_json=POLICY_RULES,
    )
    assert v2.document.version_no == 2
    after = await policies_svc.search_policies(db_session, query="controller approval GSTIN")
    assert all(hit.version_no == 2 for hit in after)


async def test_evaluate_invoice_policy_records_anchored_claims_and_is_idempotent(
    db_session: AsyncSession,
) -> None:
    """Policy evaluation writes anchored evidence+claims, audits once, and keeps guard happy."""
    env = await _seed_policy_env(db_session, grand_total_paise=10_000_000)
    await db_session.execute(text("SET LOCAL ROLE proofrail_app"))
    await set_tenant_context(db_session, env.org_id)

    # Fails closed when no active policy exists
    with pytest.raises(PolicyMissingError):
        await policies_svc.evaluate_invoice_policy(db_session, env.org_id, env.invoice_id)

    await policies_svc.publish_policy_document(
        db_session,
        env.org_id,
        code="AP-LIMITS",
        title="AP Limits",
        body_text=POLICY_BODY,
        rules_json=POLICY_RULES,
    )

    first = await policies_svc.evaluate_invoice_policy(db_session, env.org_id, env.invoice_id)
    assert first is not None
    assert first.requirement.required_role == "controller"
    assert first.requirement.min_approvals == 1
    assert len(first.claim_ids) >= 1
    assert first.audited is True

    # Idempotent re-run in same epoch reuses existing valid claims and writes no duplicate audit
    second = await policies_svc.evaluate_invoice_policy(db_session, env.org_id, env.invoice_id)
    assert second is not None
    assert second.claim_ids == first.claim_ids
    assert second.audited is False

    # Verify recorded policy claims are anchored and compatible with guard_invoice
    guard_out = await guard_run.guard_invoice(db_session, env.org_id, env.invoice_id)
    assert guard_out is not None
    assert not any(r.startswith("unanchored:policy:") for r in guard_out.decision.reasons)
    assert (await verify_audit_chain(db_session, env.org_id)).valid


async def test_policy_http_routes_publish_search_and_evaluate(db_session: AsyncSession) -> None:
    """HTTP routes enforce CSRF/RBAC and wire publish -> search -> invoice policy-check."""
    env = await _seed_policy_env(db_session, grand_total_paise=2_500_000)
    await db_session.execute(text("SET LOCAL ROLE proofrail_app"))

    app = FastAPI()
    app.add_exception_handler(DomainError, domain_error_handler)
    app.include_router(auth_router, prefix="/api/v1")
    app.include_router(policies_router, prefix="/api/v1")
    app.include_router(invoices_router, prefix="/api/v1")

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

        # Missing CSRF rejected
        no_csrf = await client.post(
            "/api/v1/policies",
            headers=cookie,
            json={"code": "AP-HTTP", "title": "HTTP Policy", "body_text": POLICY_BODY},
        )
        assert no_csrf.status_code == 403

        # Publish policy
        created = await client.post(
            "/api/v1/policies",
            headers=headers,
            json={
                "code": "AP-HTTP",
                "title": "HTTP Policy",
                "body_text": POLICY_BODY,
                "rules_json": POLICY_RULES,
            },
        )
        assert created.status_code == 201
        assert created.json()["chunk_count"] == 3

        # List & search
        listed = await client.get("/api/v1/policies", headers=cookie)
        assert listed.status_code == 200
        assert [p["code"] for p in listed.json()] == ["AP-HTTP"]

        found = await client.get(
            "/api/v1/policies/search",
            params={"q": "approval threshold"},
            headers=cookie,
        )
        assert found.status_code == 200
        assert len(found.json()) >= 1

        # Evaluate invoice policy -> stores claims & resolves approver tier
        checked = await client.post(
            f"/api/v1/invoices/{env.invoice_id}/policy-check",
            headers=headers,
        )
        assert checked.status_code == 200
        body = checked.json()
        assert body["required_role"] == "approver"
        assert body["min_approvals"] == 1
        assert len(body["claim_ids"]) >= 1
        assert body["audited"] is True
