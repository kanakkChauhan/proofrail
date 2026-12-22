"""Create or refresh a local development org, user, vendor and permissions. Dev only.

Run with `make seed`. Needs the superuser DATABASE_URL (proofrail_app cannot insert
organizations) and refuses to run against anything but localhost.
The password comes from DEV_SEED_PASSWORD; if unset and the user is new, one is generated
and printed once. Nothing secret is stored in this file.
"""

import asyncio
import hashlib
import os
import secrets

from sqlalchemy import select, text

from app.config import get_settings
from app.db.models.identity import Organization, User
from app.db.session import build_engine, build_session_factory
from app.db.session import set_tenant_context
from app.security.passwords import PasswordService

ORG_SLUG = "dev-org"
EMAIL = "clerk@dev.proofrail.invalid"
USER_ROLE = "clerk"
PERMISSIONS = {
    "document.upload": "Upload documents",
    "document.read": "Read documents and their processing status",
    "invoice.read": "Read invoices and their extraction evidence",
    "invoice.guard": "Run deterministic guard on invoices",
    "invoice.match": "Run gated three-way matching on invoices",
    "policy.read": "Read policy documents and citations",
    "policy.write": "Publish policy documents",
    "policy.evaluate": "Evaluate approval policies for invoices",
    "agent.read": "Read agent runs and proposals",
    "agent.run": "Run read/propose-only invoice investigations",
    "agent.review": "Approve or reject agent proposals",
}
GRANT_TO_ROLES = ("clerk", "org_admin")
DEV_VENDOR = ("DEV-ACME", "Acme Traders Pvt Ltd", "27AAPFU0939F1ZV", "27")


async def main() -> None:
    url = get_settings().database_url
    if "@localhost" not in url and "@127.0.0.1" not in url:
        raise SystemExit("refusing to seed: DATABASE_URL is not a local database")

    engine = build_engine()
    factory = build_session_factory(engine)
    passwords = PasswordService()
    supplied = os.environ.get("DEV_SEED_PASSWORD")
    generated: str | None = None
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
                for role in GRANT_TO_ROLES:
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

            await session.execute(
                text(
                    "INSERT INTO public.user_roles (org_id, user_id, role_key) "
                    "VALUES (:o, :u, :r) ON CONFLICT DO NOTHING"
                ),
                {"o": org.id, "u": user.id, "r": USER_ROLE},
            )
            await set_tenant_context(session, org.id)
            has_policy = (
                await session.execute(
                    text(
                        "SELECT 1 FROM public.policy_documents "
                        "WHERE org_id = :o AND code = 'AP-LIMITS' AND status = 'active' LIMIT 1"
                    ),
                    {"o": org.id},
                )
            ).first()
            if has_policy is None:
                policy_body = (
                    "# Approval Limits\n"
                    "Invoices up to INR 50,000 require one approver approval threshold.\n"
                )
                digest = hashlib.sha256(policy_body.encode("utf-8")).digest()
                doc_id = (
                    await session.execute(
                        text(
                            "INSERT INTO public.policy_documents "
                            "(org_id, code, title, version_no, status, body_text, content_sha256, rules_json) "
                            "VALUES (:o, 'AP-LIMITS', 'Default Approval Limits', 1, 'active', ":body, 
                            ":sha, CAST(:rules AS jsonb)) RETURNING id"
                        ),
                        {
                            "o": org.id,
                            "body": policy_body,
                            "sha": digest,
                            "rules": (
                                '{"approval_tiers":[{"min_paise":0,"max_paise":5000000,'
                                '"required_role":"approver","min_approvals":1}]}'
                            ),
                        },
                    )
                ).scalar_one()
                await session.execute(
                    text(
                        "INSERT INTO public.policy_chunks "
                        "(org_id, policy_document_id, chunk_no, section_heading, body_text) "
                        "VALUES (:o, :doc_id, 0, 'Approval Limits', "
                        "'Invoices up to INR 50,000 require one approver approval threshold.')"
                    ),
                    {"o": org.id, "doc_id": doc_id},
                )
            await session.commit()
    finally:
        await engine.dispose()

    print(f"dev org slug : {ORG_SLUG} (state code 27)")
    print(f"dev user     : {EMAIL} (role {USER_ROLE})")
    print(f"dev vendor   : {DEV_VENDOR[1]} (GSTIN {DEV_VENDOR[2]})")
    if generated is not None:
        print(f"generated password (shown once): {generated}")
    elif supplied:
        print("password     : taken from DEV_SEED_PASSWORD")
    else:
        print("password     : unchanged (user already existed)")


if __name__ == "__main__":
    asyncio.run(main())
