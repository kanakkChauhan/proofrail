"""Real-Postgres DB & HTTP tests for M8/D-025 approvals, roles, limits, and SoD."""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID, uuid4

import httpx
import pytest
from argon2 import PasswordHasher
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db_session
from app.api.errors import domain_error_handler
from app.api.v1.approvals import router as approvals_router
from app.api.v1.auth import router as auth_router
from app.config import Settings
from app.db.models.documents import Document, DocumentVersion, ExtractionRun
from app.db.models.identity import (
    Organization,
    Permission,
    Role,
    RolePermission,
    User,
    UserRole,
)
from app.db.models.transactions import Invoice, InvoiceVersion
from app.db.session import set_tenant_context
from app.domain.errors import DomainError
from app.security.passwords import PasswordService
from app.services import approvals as approvals_svc
from app.services.auth import AuthService

FAST = PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1)
SAMPLE = "synthetic-approval-pass"


@dataclass
class ApprovalEnv:
    org_id: UUID
    other_org_id: UUID
    creator_id: UUID
    approver_id: UUID
    second_approver_id: UUID
    org_admin_only_id: UUID
    no_limit_id: UUID
    low_limit_id: UUID
    controller_id: UUID
    slug: str
    creator_email: str
    approver_email: str
    second_approver_email: str
    org_admin_only_email: str
    no_limit_email: str
    low_limit_email: str
    controller_email: str
    other_slug: str
    other_email: str
    invoice_id: UUID


async def _ensure_role(db: AsyncSession, key: str) -> None:
    if await db.get(Role, key) is None:
        db.add(Role(key=key, description=key))
        await db.flush()


async def _seed_approval_env(
    db: AsyncSession,
    *,
    invoice_status: str = "READY_FOR_PAYMENT",
    policy_value: str = "AP-LIMITS v1 §1",
    grand_total_paise: int = 100_000,
) -> ApprovalEnv:
    passwords = PasswordService(FAST)
    org = Organization(name="Appr Org", slug=f"appr-{uuid4().hex[:8]}")
    other = Organization(name="Other Appr Org", slug=f"appr-other-{uuid4().hex[:8]}")
    db.add_all([org, other])
    await db.flush()

    def mk_user(oid: UUID, prefix: str) -> tuple[User, str]:
        em = f"{prefix}-{uuid4().hex[:6]}@synthetic.invalid"
        return (
            User(
                org_id=oid,
                email=em,
                display_name=prefix,
                password_hash=passwords.hash_password(SAMPLE),
                status="active",
            ),
            em,
        )

    creator, creator_email = mk_user(org.id, "creator")
    approver, approver_email = mk_user(org.id, "approver")
    approver2, second_email = mk_user(org.id, "approver2")
    org_admin_only, org_admin_email = mk_user(org.id, "orgadmin")
    no_limit, no_limit_email = mk_user(org.id, "nolimit")
    low_limit, low_limit_email = mk_user(org.id, "lowlimit")
    controller, controller_email = mk_user(org.id, "controller")
    other_user, other_email = mk_user(other.id, "other")
    db.add_all(
        [
            creator,
            approver,
            approver2,
            org_admin_only,
            no_limit,
            low_limit,
            controller,
            other_user,
        ]
    )
    await db.flush()

    perm_role = f"appr_perm_{uuid4().hex[:8]}"
    for rkey in (perm_role, "approver", "controller", "finance_director", "org_admin"):
        await _ensure_role(db, rkey)
    for perm_key in ("invoice.read", "invoice.approve"):
        if await db.get(Permission, perm_key) is None:
            db.add(Permission(key=perm_key, description=perm_key))
            await db.flush()
        db.add(RolePermission(role_key=perm_role, permission_key=perm_key))

    for u, oid in (
        (creator, org.id),
        (approver, org.id),
        (approver2, org.id),
        (org_admin_only, org.id),
        (no_limit, org.id),
        (low_limit, org.id),
        (controller, org.id),
        (other_user, other.id),
    ):
        db.add(UserRole(org_id=oid, user_id=u.id, role_key=perm_role))

    db.add_all(
        [
            UserRole(org_id=org.id, user_id=creator.id, role_key="approver"),
            UserRole(org_id=org.id, user_id=approver.id, role_key="approver"),
            UserRole(org_id=org.id, user_id=approver2.id, role_key="approver"),
            UserRole(org_id=org.id, user_id=no_limit.id, role_key="approver"),
            UserRole(org_id=org.id, user_id=low_limit.id, role_key="approver"),
            UserRole(org_id=org.id, user_id=org_admin_only.id, role_key="org_admin"),
            UserRole(org_id=org.id, user_id=controller.id, role_key="controller"),
        ]
    )
    await db.flush()

    for uid, limit_p in (
        (creator.id, 10_000_000),
        (approver.id, 10_000_000),
        (approver2.id, 10_000_000),
        (org_admin_only.id, 10_000_000),
        (low_limit.id, 50_000),
        (controller.id, 10_000_000),
    ):
        await db.execute(
            text(
                "INSERT INTO public.approval_limits (org_id, user_id, limit_paise, valid_during) "
                "VALUES (:o, :u, :lim, tstzrange(now() - interval '1 day', NULL))"
            ),
            {"o": org.id, "u": uid, "lim": limit_p},
        )

    doc = Document(org_id=org.id, doc_type="invoice", created_by=creator.id)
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
        uploaded_by=creator.id,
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
        invoice_number_norm=f"INV-APPR-{uuid4().hex[:6]}",
        fiscal_year="2026-27",
        status=invoice_status,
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

    ev_id = (
        await db.execute(
            text(
                "INSERT INTO public.evidence ("
                "org_id, invoice_id, document_version_id, extraction_run_id, "
                "field, raw_text, anchor_status, page_no, box) "
                "VALUES (:org, :inv, :dv, :er, 'policy:AP-LIMITS', :val, 'anchored', "
                "1, '[0,0,1,1]'::jsonb) RETURNING id"
            ),
            {"org": org.id, "inv": inv.id, "dv": doc_ver.id, "er": run.id, "val": policy_value},
        )
    ).scalar_one()
    await db.execute(
        text(
            "INSERT INTO public.claims ("
            "org_id, invoice_id, evidence_id, field, value_raw, "
            "anchor_status, status, evidence_epoch) "
            "VALUES (:org, :inv, :ev, 'policy:AP-LIMITS', :val, 'anchored', 'valid', 1)"
        ),
        {"org": org.id, "inv": inv.id, "ev": ev_id, "val": policy_value},
    )
    await db.flush()

    return ApprovalEnv(
        org_id=org.id,
        other_org_id=other.id,
        creator_id=creator.id,
        approver_id=approver.id,
        second_approver_id=approver2.id,
        org_admin_only_id=org_admin_only.id,
        no_limit_id=no_limit.id,
        low_limit_id=low_limit.id,
        controller_id=controller.id,
        slug=org.slug,
        creator_email=creator_email,
        approver_email=approver_email,
        second_approver_email=second_email,
        org_admin_only_email=org_admin_email,
        no_limit_email=no_limit_email,
        low_limit_email=low_limit_email,
        controller_email=controller_email,
        other_slug=other.slug,
        other_email=other_email,
        invoice_id=inv.id,
    )


async def _login_headers(client: httpx.AsyncClient, slug: str, email: str) -> dict[str, str]:
    resp = await client.post(
        "/api/v1/auth/login",
        json={"org_slug": slug, "email": email, "password": SAMPLE},
    )
    assert resp.status_code == 200
    cookie = resp.headers.get_list("set-cookie")[0].split(";", 1)[0]
    csrf = resp.json()["csrf_token"]
    return {"Cookie": cookie, "X-CSRF-Token": csrf}


def _make_app(db_session: AsyncSession) -> FastAPI:
    app = FastAPI()
    app.add_exception_handler(DomainError, domain_error_handler)
    app.include_router(auth_router, prefix="/api/v1")
    app.include_router(approvals_router, prefix="/api/v1")

    async def override_db() -> AsyncIterator[AsyncSession]:
        db_session.expire_all()
        yield db_session

    app.dependency_overrides[get_db_session] = override_db
    app.state.auth_service = AuthService(Settings(), PasswordService(FAST))
    return app


async def test_approvals_sod_roles_limits_status_gate_and_rls(
    db_session: AsyncSession,
) -> None:
    """Covers READY_FOR_PAYMENT gate, roles, limits, SoD, stale epoch, duplicates, and RLS."""
    env = await _seed_approval_env(db_session)
    blocked_envs = [
        await _seed_approval_env(db_session, invoice_status=st)
        for st in ("VALIDATING", "EXCEPTION", "DUPLICATE_BLOCKED", "ON_HOLD")
    ]
    await db_session.execute(text("SET LOCAL ROLE proofrail_app"))
    app = _make_app(db_session)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        # Non-READY_FOR_PAYMENT invoices rejected on request (409)
        for b_env in blocked_envs:
            hdr = await _login_headers(client, b_env.slug, b_env.creator_email)
            r = await client.post(
                f"/api/v1/approvals/invoices/{b_env.invoice_id}/request", headers=hdr
            )
            assert r.status_code == 409

        creator_hdr = await _login_headers(client, env.slug, env.creator_email)
        approver_hdr = await _login_headers(client, env.slug, env.approver_email)
        org_admin_hdr = await _login_headers(client, env.slug, env.org_admin_only_email)
        no_lim_hdr = await _login_headers(client, env.slug, env.no_limit_email)
        low_lim_hdr = await _login_headers(client, env.slug, env.low_limit_email)
        other_hdr = await _login_headers(client, env.other_slug, env.other_email)

        req_resp = await client.post(
            f"/api/v1/approvals/invoices/{env.invoice_id}/request",
            headers=creator_hdr,
        )
        assert req_resp.status_code == 200
        appr_id = req_resp.json()["id"]
        assert req_resp.json()["status"] == "pending"

        # Cross-tenant isolation
        assert (await client.get("/api/v1/approvals", headers=other_hdr)).json() == []
        assert (
            await client.post(
                f"/api/v1/approvals/{appr_id}/decide",
                json={"decision": "approve"},
                headers=other_hdr,
            )
        ).status_code == 404

        # org_admin alone does NOT implicitly outrank approver (403)
        assert (
            await client.post(
                f"/api/v1/approvals/{appr_id}/decide",
                json={"decision": "approve"},
                headers=org_admin_hdr,
            )
        ).status_code == 403

        # Missing approval_limits row denied (403) and exceeded limit denied (403)
        assert (
            await client.post(
                f"/api/v1/approvals/{appr_id}/decide",
                json={"decision": "approve"},
                headers=no_lim_hdr,
            )
        ).status_code == 403
        assert (
            await client.post(
                f"/api/v1/approvals/{appr_id}/decide",
                json={"decision": "approve"},
                headers=low_lim_hdr,
            )
        ).status_code == 403

        # Creator SoD blocked (403)
        assert (
            await client.post(
                f"/api/v1/approvals/{appr_id}/decide",
                json={"decision": "approve"},
                headers=creator_hdr,
            )
        ).status_code == 403

        # Valid approver approves -> APPROVED + bumped row_version
        ok_resp = await client.post(
            f"/api/v1/approvals/{appr_id}/decide",
            json={"decision": "approve", "reason": "verified"},
            headers=approver_hdr,
        )
        assert ok_resp.status_code == 200
        assert ok_resp.json()["status"] == "approved"

        # Duplicate decision blocked (409)
        assert (
            await client.post(
                f"/api/v1/approvals/{appr_id}/decide",
                json={"decision": "approve"},
                headers=approver_hdr,
            )
        ).status_code == 409

        # Stale epoch fails closed
        await set_tenant_context(db_session, env.org_id)
        await db_session.execute(
            text(
                "UPDATE public.invoices "
                "SET evidence_epoch = 2, status = 'READY_FOR_PAYMENT' WHERE id = :id"
            ),
            {"id": env.invoice_id},
        )
        stale_req = await client.post(
            f"/api/v1/approvals/invoices/{env.invoice_id}/request",
            headers=creator_hdr,
        )
        assert stale_req.status_code == 422


async def test_approval_dual_quorum_non_awaiting_and_append_only_trigger(
    db_session: AsyncSession,
) -> None:
    """Verifies dual distinct-approver quorum, non-AWAITING_APPROVAL denial, and trigger."""
    env = await _seed_approval_env(
        db_session,
        policy_value="AP-LIMITS v1 §2 (approver, dual)",
    )
    await set_tenant_context(db_session, env.org_id)
    rec = await approvals_svc.request_invoice_approval(
        db_session,
        env.org_id,
        env.invoice_id,
        actor_user_id=env.creator_id,
        actor_ref=f"user:{env.creator_id}",
        request_id="req-dual-1",
    )

    # First distinct approver -> still pending (1/2)
    r1 = await approvals_svc.decide_approval(
        db_session,
        env.org_id,
        rec.id,
        decision="approve",
        reason="first",
        actor_type="human",
        actor_user_id=env.approver_id,
        actor_ref=f"user:{env.approver_id}",
        request_id="req-dual-2",
    )
    assert r1.status == "pending"
    assert r1.approvals_recorded == 1

    # Moving invoice out of AWAITING_APPROVAL blocks decide (IllegalTransitionError)
    await db_session.execute(
        text("UPDATE public.invoices SET status = 'ON_HOLD' WHERE id = :id"),
        {"id": env.invoice_id},
    )
    with pytest.raises(DomainError):
        await approvals_svc.decide_approval(
            db_session,
            env.org_id,
            rec.id,
            decision="approve",
            reason="while on hold",
            actor_type="human",
            actor_user_id=env.second_approver_id,
            actor_ref=f"user:{env.second_approver_id}",
            request_id="req-dual-hold",
        )

    # Restore AWAITING_APPROVAL -> controller outranks approver and completes 2/2 quorum
    await db_session.execute(
        text("UPDATE public.invoices SET status = 'AWAITING_APPROVAL' WHERE id = :id"),
        {"id": env.invoice_id},
    )
    r2 = await approvals_svc.decide_approval(
        db_session,
        env.org_id,
        rec.id,
        decision="approve",
        reason="second",
        actor_type="human",
        actor_user_id=env.controller_id,
        actor_ref=f"user:{env.controller_id}",
        request_id="req-dual-3",
    )
    assert r2.status == "approved"
    assert r2.approvals_recorded == 2

    with pytest.raises(DBAPIError):
        await db_session.execute(
            text("UPDATE public.approval_decisions SET reason = 'tampered' WHERE approval_id = :a"),
            {"a": rec.id},
        )
