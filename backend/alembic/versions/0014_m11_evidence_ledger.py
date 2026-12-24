"""m11 tamper-evident evidence_packs ledger table and dedicated permissions

Revision ID: 0014_m11_evidence_ledger
Revises: 0013_d025_approval_binding
Create Date: 2026-12-24 16:40:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0014_m11_evidence_ledger"
down_revision: str | Sequence[str] | None = "0013_d025_approval_binding"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_PERMS = (
    ("ledger.read", "Read and verify sealed AP evidence packs"),
    ("ledger.export", "Seal new tamper-evident AP evidence packs"),
)

_STATEMENTS = (
    """
    CREATE TABLE public.evidence_packs (
        id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        org_id uuid NOT NULL REFERENCES public.organizations(id),
        invoice_id uuid NOT NULL REFERENCES public.invoices(id),
        evidence_epoch bigint NOT NULL,
        pack_version text NOT NULL DEFAULT 'v1',
        pack_sha256 bytea NOT NULL,
        pack_json jsonb NOT NULL,
        audit_chain_valid boolean NOT NULL,
        created_by uuid REFERENCES public.users(id),
        created_at timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT evidence_packs_sha256_len CHECK (octet_length(pack_sha256) = 32),
        CONSTRAINT evidence_packs_audit_valid CHECK (audit_chain_valid = true)
    )
    """,
    "CREATE INDEX evidence_packs_org_invoice_idx "
    "ON public.evidence_packs (org_id, invoice_id, created_at DESC)",
    "GRANT SELECT, INSERT ON public.evidence_packs TO proofrail_app",
)


def _copy_tenant_policy(conn: sa.Connection) -> None:
    row = conn.execute(
        sa.text(
            "SELECT policyname, array_to_string(roles, ','), qual, with_check "
            "FROM pg_policies WHERE schemaname = 'public' AND tablename = 'agent_runs' "
            "ORDER BY (cmd = 'ALL') DESC, policyname LIMIT 1"
        )
    ).first()
    if row is None:
        raise RuntimeError("agent_runs has no RLS policy to copy")
    name, roles, qual, check = row
    target = "" if roles in ("", "public") else f" TO {roles}"
    op.execute("ALTER TABLE public.evidence_packs ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE public.evidence_packs FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {name} ON public.evidence_packs{target} "
        f"USING ({qual}) WITH CHECK ({check or qual})"
    )


def _copy_append_only_triggers(conn: sa.Connection) -> None:
    rows = conn.execute(
        sa.text(
            "SELECT t.tgname, n.nspname || '.' || p.proname, t.tgtype, t.tgnargs "
            "FROM pg_trigger t JOIN pg_proc p ON p.oid = t.tgfoid "
            "JOIN pg_namespace n ON n.oid = p.pronamespace "
            "WHERE t.tgrelid = CAST('public.agent_steps' AS regclass) "
            "AND NOT t.tgisinternal ORDER BY t.tgname"
        )
    ).all()
    made = 0
    for _name, function, tgtype, nargs in rows:
        if tgtype & 4 or nargs:
            continue
        events = " OR ".join(
            e for bit, e in ((8, "DELETE"), (16, "UPDATE"), (32, "TRUNCATE")) if tgtype & bit
        )
        timing = "BEFORE" if tgtype & 2 else "AFTER"
        level = "ROW" if tgtype & 1 else "STATEMENT"
        op.execute(
            f"CREATE TRIGGER evidence_packs_append_only_{made} {timing} {events} "
            f"ON public.evidence_packs FOR EACH {level} EXECUTE FUNCTION {function}()"
        )
        made += 1
    if made == 0:
        raise RuntimeError("no append-only triggers found on agent_steps to copy")


def upgrade() -> None:
    for stmt in _STATEMENTS:
        op.execute(stmt)
    conn = op.get_bind()
    _copy_tenant_policy(conn)
    _copy_append_only_triggers(conn)
    for key, desc in _PERMS:
        op.execute(
            f"INSERT INTO public.permissions (key, description) "
            f"VALUES ('{key}', '{desc}') ON CONFLICT (key) DO NOTHING"
        )
    keys_sql = ", ".join(f"'{k}'" for k, _ in _PERMS)
    op.execute(
        f"""
        INSERT INTO public.role_permissions (role_key, permission_key)
        SELECT 'org_admin', p.key
        FROM public.permissions AS p
        WHERE p.key IN ({keys_sql})
          AND EXISTS (SELECT 1 FROM public.roles WHERE key = 'org_admin')
        ON CONFLICT DO NOTHING
        """
    )


def downgrade() -> None:
    keys_sql = ", ".join(f"'{k}'" for k, _ in _PERMS)
    op.execute(f"DELETE FROM public.role_permissions WHERE permission_key IN ({keys_sql})")
    op.execute(f"DELETE FROM public.permissions WHERE key IN ({keys_sql})")
    op.execute("DROP TABLE IF EXISTS public.evidence_packs")
