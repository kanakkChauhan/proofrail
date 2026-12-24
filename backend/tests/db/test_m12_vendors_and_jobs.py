"""Real-Postgres DB, HTTP, RLS, RBAC, and worker-job tests for M12."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from uuid import UUID, uuid4

import httpx
from argon2 import PasswordHasher
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db_session
from app.api.errors import domain_error_handler
from app.api.v1.auth import router as auth_router
from app.api.v1.ops import router as ops_router
from app.api.v1.vendors import router as vendors_router
from app.config import Settings, get_settings
from app.db.audit import append_audit_event
from app.db.models.documents import Document, DocumentVersion, ExtractionRun
from app.db.models.identity import Organization, Permission, Role, RolePermission, User, UserRole
from app.db.models.transactions import Invoice, InvoiceVersion
from app.db.session import build_engine, build_session_factory, set_tenant_context
from app.domain.errors import DomainError
from app.erp.simulated import SimulatedErpClient
from app.security.passwords import PasswordService
from app.services.auth import AuthService
from app.services.jobs import JobRunner
from app.workers.jobs.maintenance import (
    LEDGER_SEAL_PACK_JOB_KIND,
    PAYMENT_RECONCILE_JOB_KIND,
    LedgerSealPackJobHandler,
    PaymentReconcileJobHandler,
)

FAST = PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1)
SAMPLE = "synthetic-m12-pass"


async def _login_headers(client: httpx.AsyncClient, slug: str, email: str) -> dict[str, str]:
    resp = await client.post(
        "/api/v1/auth/login",
        json={"org_slug": slug, "email": email, "password": SAMPLE},
    )
    assert resp.status_code == 200
    cookie = resp.headers.get_list("set-cookie")[0].split(";", 1)[0]
    csrf = resp.json()["csrf_token"]
    return {"Cookie": cookie, "X-CSRF-Token": csrf}


async def test_m12_vendor_master_contacts_rbac_and_rls(db_session: AsyncSession) -> None:
    """Covers vendor creation, status transitions, contact lifecycle, RBAC, and RLS."""
    passwords = PasswordService(FAST)
    org = Organization(name="M12 Org", slug=f"m12-{uuid4().hex[:8]}")
    other = Organization(name="M12 Other", slug=f"m12-other-{uuid4().hex[:8]}")
    db_session.add_all([org, other])
    await db_session.flush()

    mgr_email = f"m12-mgr-{uuid4().hex[:6]}@synthetic.invalid"
    rd_email = f"m12-rd-{uuid4().hex[:6]}@synthetic.invalid"
    oth_email = f"m12-oth-{uuid4().hex[:6]}@synthetic.invalid"
    mgr = User(
        org_id=org.id,
        email=mgr_email,
        display_name="Mgr",
        password_hash=passwords.hash_password(SAMPLE),
        status="active",
    )
    rd = User(
        org_id=org.id,
        email=rd_email,
        display_name="Reader",
        password_hash=passwords.hash_password(SAMPLE),
        status="active",
    )
    oth = User(
        org_id=other.id,
        email=oth_email,
        display_name="Other",
        password_hash=passwords.hash_password(SAMPLE),
        status="active",
    )
    db_session.add_all([mgr, rd, oth])
    await db_session.flush()

    mgr_role = f"m12_mgr_{uuid4().hex[:8]}"
    rd_role = f"m12_rd_{uuid4().hex[:8]}"
    db_session.add_all([Role(key=mgr_role, description="mgr"), Role(key=rd_role, description="rd")])
    await db_session.flush()
    for pkey in ("vendor.read", "vendor.manage"):
        if await db_session.get(Permission, pkey) is None:
            db_session.add(Permission(key=pkey, description=pkey))
            await db_session.flush()
        db_session.add(RolePermission(role_key=mgr_role, permission_key=pkey))
    db_session.add(RolePermission(role_key=rd_role, permission_key="vendor.read"))
    db_session.add_all(
        [
            UserRole(org_id=org.id, user_id=mgr.id, role_key=mgr_role),
            UserRole(org_id=org.id, user_id=rd.id, role_key=rd_role),
            UserRole(org_id=other.id, user_id=oth.id, role_key=mgr_role),
        ]
    )
    await db_session.flush()

    org_slug, other_slug = org.slug, other.slug
    await db_session.execute(text("SET LOCAL ROLE proofrail_app"))

    app = FastAPI()
    app.add_exception_handler(DomainError, domain_error_handler)
    app.include_router(auth_router, prefix="/api/v1")
    app.include_router(vendors_router, prefix="/api/v1")

    async def override_db() -> AsyncIterator[AsyncSession]:
        db_session.expire_all()
        yield db_session

    app.dependency_overrides[get_db_session] = override_db
    app.state.auth_service = AuthService(Settings(), PasswordService(FAST))

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        mgr_hdr = await _login_headers(client, org_slug, mgr_email)
        rd_hdr = await _login_headers(client, org_slug, rd_email)
        oth_hdr = await _login_headers(client, other_slug, oth_email)

        code = f"VND-{uuid4().hex[:6].upper()}"
        # Reader cannot create vendor (403)
        assert (
            await client.post(
                "/api/v1/vendors",
                json={"code": code, "legal_name": "Denied Pvt"},
                headers=rd_hdr,
            )
        ).status_code == 403

        # Manager creates vendor (200); duplicate code returns 409
        created = await client.post(
            "/api/v1/vendors",
            json={
                "code": code,
                "legal_name": "M12 Controls Pvt Ltd",
                "gstin": f"27{uuid4().hex[:10].upper()}1Z5",
                "state_code": "27",
            },
            headers=mgr_hdr,
        )
        assert created.status_code == 200
        vid = created.json()["id"]
        assert created.json()["status"] == "active"

        dup = await client.post(
            "/api/v1/vendors",
            json={"code": code, "legal_name": "Duplicate Pvt"},
            headers=mgr_hdr,
        )
        assert dup.status_code == 409

        # Cross-tenant RLS blocks visibility
        assert (await client.get("/api/v1/vendors", headers=oth_hdr)).json() == []
        assert (await client.get(f"/api/v1/vendors/{vid}", headers=oth_hdr)).status_code == 404

        # Transition vendor to on_hold (bumps epoch & row_version)
        hold = await client.post(
            f"/api/v1/vendors/{vid}/status",
            json={"status": "on_hold", "reason": "KYC refresh"},
            headers=mgr_hdr,
        )
        assert hold.status_code == 200
        assert hold.json()["status"] == "on_hold"
        assert hold.json()["evidence_epoch"] == 1
        assert hold.json()["row_version"] == 1

        # Register phone contact -> freeze -> supersede -> further mutation blocked (409)
        c_res = await client.post(
            f"/api/v1/vendors/{vid}/contacts",
            json={
                "kind": "phone",
                "value": "+91 98111-22334",
                "label": "Treasury Desk",
                "registered_via": "onboarding",
            },
            headers=mgr_hdr,
        )
        assert c_res.status_code == 200
        cid = c_res.json()["id"]
        assert c_res.json()["value"] == "+919811122334"

        frz = await client.post(
            f"/api/v1/vendors/{vid}/contacts/{cid}/status",
            json={"status": "frozen", "reason": "temp hold"},
            headers=mgr_hdr,
        )
        assert frz.status_code == 200
        assert frz.json()["status"] == "frozen"

        sup = await client.post(
            f"/api/v1/vendors/{vid}/contacts/{cid}/status",
            json={"status": "superseded", "reason": "rotated"},
            headers=mgr_hdr,
        )
        assert sup.status_code == 200
        assert sup.json()["status"] == "superseded"

        assert (
            await client.post(
                f"/api/v1/vendors/{vid}/contacts/{cid}/status",
                json={"status": "active"},
                headers=mgr_hdr,
            )
        ).status_code == 409

        detail = await client.get(f"/api/v1/vendors/{vid}", headers=rd_hdr)
        assert detail.status_code == 200
        assert detail.json()["vendor"]["active_contact_count"] == 0
        assert len(detail.json()["contacts"]) == 1


async def test_m12_background_worker_jobs_seal_pack_and_reconcile() -> None:
    """Real-commit test: enqueue via ops routes & execute via JobRunner maintenance handlers."""
    admin_engine = build_engine()
    app_engine = build_engine(get_settings().app_database_url.get_secret_value())
    admin_factory = build_session_factory(admin_engine)
    app_factory = build_session_factory(app_engine)
    passwords = PasswordService(FAST)
    settings = Settings()

    try:
        async with admin_factory() as seed:
            org = Organization(name="M12 Job Org", slug=f"m12-job-{uuid4().hex[:8]}")
            seed.add(org)
            await seed.flush()
            u_email = f"m12-job-{uuid4().hex[:6]}@synthetic.invalid"
            user = User(
                org_id=org.id,
                email=u_email,
                display_name="Job Admin",
                password_hash=passwords.hash_password(SAMPLE),
                status="active",
            )
            seed.add(user)
            await seed.flush()

            rkey = f"m12_job_role_{uuid4().hex[:8]}"
            seed.add(Role(key=rkey, description="jobs"))
            await seed.flush()
            enqueue_perm = "jobs.enqueue"
            if await seed.get(Permission, enqueue_perm) is None:
                seed.add(Permission(key=enqueue_perm, description="enqueue"))
                await seed.flush()
            seed.add(RolePermission(role_key=rkey, permission_key=enqueue_perm))
            seed.add(UserRole(org_id=org.id, user_id=user.id, role_key=rkey))

            doc = Document(org_id=org.id, doc_type="invoice", created_by=user.id)
            seed.add(doc)
            await seed.flush()
            dv = DocumentVersion(
                org_id=org.id,
                document_id=doc.id,
                version_no=1,
                storage_key=f"orgs/{org.id}/raw/{uuid4().hex}",
                sha256=uuid4().bytes + uuid4().bytes,
                size_bytes=64,
                mime="application/pdf",
                status="processed",
                uploaded_by=user.id,
            )
            seed.add(dv)
            await seed.flush()
            now = datetime.now(UTC)
            er = ExtractionRun(
                org_id=org.id,
                document_version_id=dv.id,
                schema_version="v1",
                strategy="text_layer",
                result={},
                risk_tier="AUTO",
                status="succeeded",
                cost_micro_usd=0,
                started_at=now,
                finished_at=now,
            )
            seed.add(er)
            await seed.flush()
            inv = Invoice(
                org_id=org.id,
                invoice_number_norm=f"INV-JOB-{uuid4().hex[:6]}",
                fiscal_year="2026-27",
                status="PAID_VERIFIED",
                source_document_id=doc.id,
                evidence_epoch=1,
            )
            seed.add(inv)
            await seed.flush()
            iv = InvoiceVersion(
                org_id=org.id,
                invoice_id=inv.id,
                version_no=1,
                taxable_paise=50_000,
                cgst_paise=0,
                sgst_paise=0,
                igst_paise=0,
                grand_total_paise=50_000,
                reason="extraction",
                extraction_run_id=er.id,
            )
            seed.add(iv)
            await seed.flush()
            inv.current_version_id = iv.id
            await set_tenant_context(seed, org.id)
            await append_audit_event(
                seed,
                org_id=org.id,
                event_type="invoice.paid_verified",
                actor_ref=f"user:{user.id}",
                subject_type="invoice",
                subject_id=inv.id,
                payload={"invoice_id": str(inv.id)},
                request_id="req-m12-job-seed",
                created_at=now,
            )
            org_id, org_slug, inv_id = org.id, org.slug, inv.id
            await seed.commit()

        app = FastAPI()
        app.add_exception_handler(DomainError, domain_error_handler)
        app.include_router(auth_router, prefix="/api/v1")
        app.include_router(ops_router, prefix="/api/v1")

        async def override_db() -> AsyncIterator[AsyncSession]:
            async with app_factory() as s:
                yield s

        app.dependency_overrides[get_db_session] = override_db
        app.state.auth_service = AuthService(settings, PasswordService(FAST))

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            hdr = await _login_headers(client, org_slug, u_email)
            enq_seal = await client.post(
                f"/api/v1/ops/jobs/seal-evidence-pack/{inv_id}", headers=hdr
            )
            assert enq_seal.status_code == 200
            seal_job_id = UUID(enq_seal.json()["job_id"])

            enq_rec = await client.post("/api/v1/ops/jobs/reconcile-payments", headers=hdr)
            assert enq_rec.status_code == 200
            rec_job_id = UUID(enq_rec.json()["job_id"])

        runner = JobRunner(app_factory, settings, f"m12-worker-{uuid4().hex[:6]}")
        runner.register(
            PAYMENT_RECONCILE_JOB_KIND,
            PaymentReconcileJobHandler(app_factory, settings, SimulatedErpClient()).handle,
        )
        runner.register(
            LEDGER_SEAL_PACK_JOB_KIND,
            LedgerSealPackJobHandler(app_factory).handle,
        )

        # Drain our two queued jobs
        processed = 0
        for _ in range(10):
            if not await runner.run_once():
                break
            processed += 1
        assert processed >= 2

        async with app_factory() as s:
            await set_tenant_context(s, org_id)
            states = (
                await s.execute(
                    text("SELECT id, state FROM public.jobs WHERE id IN (:j1, :j2)"),
                    {"j1": seal_job_id, "j2": rec_job_id},
                )
            ).all()
            assert {r.id: str(r.state) for r in states} == {
                seal_job_id: "done",
                rec_job_id: "done",
            }
            pack_cnt = int(
                (
                    await s.execute(
                        text("SELECT count(*) FROM public.evidence_packs WHERE invoice_id = :i"),
                        {"i": inv_id},
                    )
                ).scalar_one()
            )
            assert pack_cnt == 1
    finally:
        await app_engine.dispose()
        await admin_engine.dispose()
