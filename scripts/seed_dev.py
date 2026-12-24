"""Create or refresh a local development org, user, vendor, permissions and policy. Dev only.

Run with `make seed`. Needs the superuser DATABASE_URL (proofrail_app cannot insert
organizations) and refuses to run against anything but localhost.
The password comes from DEV_SEED_PASSWORD; if unset and the user is new, one is generated
and printed once. Nothing secret is stored in this file.
"""

import asyncio
import os
import secrets

from sqlalchemy import select, text

from app.config import get_settings
from app.db.models.identity import Organization, User
from app.db.session import build_engine, build_session_factory, set_tenant_context
from app.security.passwords import PasswordService
from app.services import policies as policies_svc

ORG_SLUG = "dev-org"
EMAIL = "clerk@dev.proofrail.invalid"
# The dev user holds both roles so every workbench control can be tried locally.
# Real tenants keep them apart: clerks never publish policies or review agent proposals.
USER_ROLES = ("clerk", "org_admin")
PERMISSIONS = {
    "document.upload": "Upload documents",
    "document.read": "Read documents and their processing status",
    "invoice.read": "Read invoices and their extraction evidence",
    "invoice.guard": "Run the deterministic guard on invoices",
    "invoice.match": "Run gated three-way matching on invoices",
    "policy.read": "Read policy documents and citations",
    "policy.write": "Publish policy documents",
    "policy.evaluate": "Evaluate approval policies for invoices",
    "agent.read": "Read agent runs and proposals",
    "agent.run": "Run read-and-propose-only invoice investigations",
    "agent.review": "Approve or reject agent proposals",
    "invoice.approve": "Approve or reject invoices",
    "payment.create": "Create and submit payment instructions",
    "payment.read": "Read payment instructions",
    "payment.reconcile": "Reconcile stale sent payments",
    "audit.read": "Read append-only tenant audit events",
    "bank_change.read": "Read vendor bank-change requests",
    "bank_change.create": "Submit vendor bank-change requests",
    "bank_change.verify": "Verify vendor bank-change sessions",
    "bank_change.apply": "Apply verified vendor bank changes",
    "bank_change.reject": "Reject or cancel bank-change requests",
    "ledger.read": "Read and verify sealed AP evidence packs",
    "ledger.export": "Seal new tamper-evident AP evidence packs",
    "vendor.read": "Read vendor master records, contacts, and masked bank accounts",
    "vendor.manage": "Create vendors, change vendor status, and manage vendor contacts",
    "jobs.enqueue": "Enqueue background maintenance jobs for reconciliation and ledger",
}
CLERK_PERMISSIONS = (
    "document.upload",
    "document.read",
    "invoice.read",
    "invoice.guard",
    "invoice.match",
    "policy.read",
    "policy.evaluate",
    "agent.read",
    "agent.run",
)
ROLE_GRANTS = {"clerk": CLERK_PERMISSIONS, "org_admin": tuple(PERMISSIONS)}
DEV_VENDOR = ("DEV-ACME", "Acme Traders Pvt Ltd", "27AAPFU0939F1ZV", "27")
POLICY_CODE = "AP-LIMITS"
POLICY_BODY = "# Approval Limits\nInvoices up to INR 50,000 require one approver.\n"
POLICY_RULES = {
    "approval_tiers": [
        {
            "min_paise": 0,
            "max_paise": 5_000_000,
            "required_role": "approver",
            "min_approvals": 1,
        }
    ]
}


async def main() -> None:
    url = get_settings().database_url
    if "@localhost" not in url and "@127.0.0.1" not in url:
        raise SystemExit("refusing to seed: DATABASE_URL is not a local database")

    engine = build_engine()
    factory = build_session_factory(engine)
    passwords = PasswordService()
    supplied = os.environ.get("DEV_SEED_PASSWORD")
    generated: str | None = None
    policy_state = ""
    try:
        async with factory() as session:
            org = (
                await session.execute(select(Organization).where(Organization.slug == ORG_SLUG))
            ).scalar_one_or_none()
            if org is None:
                org = Organization(name="Dev Org", slug=ORG_SLUG)
                session.add(org)
                await session.flush()
            org.settings = {**org.settings, "state_code": "27"}

            for key, description in PERMISSIONS.items():
                await session.execute(
                    text(
                        "INSERT INTO public.permissions (key, description) "
                        "VALUES (:k, :d) ON CONFLICT DO NOTHING"
                    ),
                    {"k": key, "d": description},
                )
            for role, keys in ROLE_GRANTS.items():
                for key in keys:
                    await session.execute(
                        text(
                            "INSERT INTO public.role_permissions (role_key, permission_key) "
                            "VALUES (:r, :p) ON CONFLICT DO NOTHING"
                        ),
                        {"r": role, "p": key},
                    )

            code, legal_name, gstin, state_code = DEV_VENDOR
            await session.execute(
                text(
                    "INSERT INTO public.vendors (org_id, code, legal_name, gstin, state_code, status) "
                    "VALUES (:o, :c, :n, :g, :s, 'active') ON CONFLICT (org_id, code) DO NOTHING"
                ),
                {"o": org.id, "c": code, "n": legal_name, "g": gstin, "s": state_code},
            )

            user = (
                await session.execute(
                    select(User).where(User.org_id == org.id, User.email == EMAIL)
                )
            ).scalar_one_or_none()
            if user is None:
                password = supplied or secrets.token_urlsafe(12)
                generated = None if supplied else password
                user = User(
                    org_id=org.id,
                    email=EMAIL,
                    display_name="Dev Clerk",
                    password_hash=passwords.hash_password(password),
                    status="active",
                )
                session.add(user)
                await session.flush()
            elif supplied:
                user.password_hash = passwords.hash_password(supplied)

            for role in USER_ROLES:
                await session.execute(
                    text(
                        "INSERT INTO public.user_roles (org_id, user_id, role_key) "
                        "VALUES (:o, :u, :r) ON CONFLICT DO NOTHING"
                    ),
                    {"o": org.id, "u": user.id, "r": role},
                )

            # Published through the real service so chunks, hashes and audit are correct.
            await set_tenant_context(session, org.id)
            existing = (
                await session.execute(
                    text(
                        "SELECT 1 FROM public.policy_documents "
                        "WHERE org_id = :o AND code = :c AND status = 'active' LIMIT 1"
                    ),
                    {"o": org.id, "c": POLICY_CODE},
                )
            ).first()
            if existing is None:
                await policies_svc.publish_policy_document(
                    session,
                    org.id,
                    code=POLICY_CODE,
                    title="Default Approval Limits",
                    body_text=POLICY_BODY,
                    rules_json=POLICY_RULES,
                )
                policy_state = "published"
            else:
                policy_state = "already active"
            await session.commit()
    finally:
        await engine.dispose()

    print(f"dev org slug : {ORG_SLUG} (state code 27)")
    print(f"dev user     : {EMAIL} (roles {', '.join(USER_ROLES)})")
    print(f"dev vendor   : {DEV_VENDOR[1]} (GSTIN {DEV_VENDOR[2]})")
    print(f"policy       : {POLICY_CODE} {policy_state}")
    if generated is not None:
        print(f"generated password (shown once): {generated}")
    elif supplied:
        print("password     : taken from DEV_SEED_PASSWORD")
    else:
        print("password     : unchanged (user already existed)")


if __name__ == "__main__":
    asyncio.run(main())
