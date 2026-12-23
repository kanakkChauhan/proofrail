"""m9 payment instructions, append-only status history, and payment/audit permissions

Revision ID: 0011_m9_payments
Revises: 0010_m9_bank_change_verification
Create Date: 2026-12-23 13:15:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0011_m9_payments"
down_revision: str | Sequence[str] | None = "0010_m9_bank_change_verification"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_STATEMENTS = (
    """
    CREATE TABLE payment_instructions (
        id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        org_id uuid NOT NULL REFERENCES organizations(id),
        invoice_id uuid NOT NULL REFERENCES invoices(id),
        amount_paise bigint NOT NULL,
        currency char(3) NOT NULL DEFAULT 'INR',
        payee_account_hmac bytea NOT NULL,
        ifsc char(11) NOT NULL,
        idempotency_key text NOT NULL,
        payload_sha256 bytea NOT NULL,
        status text NOT NULL DEFAULT 'CREATED',
        evidence_epoch bigint NOT NULL,
        approval_id uuid NOT NULL REFERENCES approvals(id),
        fact_version_id uuid NOT NULL REFERENCES fact_versions(id),
        erp_reference text,
        failure_reason text,
        created_by uuid NOT NULL REFERENCES users(id),
        sent_at timestamptz,
        confirmed_at timestamptz,
        created_at timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT uq_payment_instructions_org_idempotency
            UNIQUE (org_id, idempotency_key),
        CONSTRAINT ck_payment_instructions_amount_positive
            CHECK (amount_paise > 0),
        CONSTRAINT ck_payment_instructions_status_valid
            CHECK (status IN ('CREATED', 'SENT', 'CONFIRMED', 'FAILED', 'RECONCILED'))
    )
    """,
    "CREATE INDEX ix_payment_instructions_org_invoice "
    "ON payment_instructions (org_id, invoice_id, created_at DESC)",
    "CREATE INDEX ix_payment_instructions_org_status_sent "
    "ON payment_instructions (org_id, status, sent_at)",
    """
    CREATE TABLE payment_status_history (
        id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        org_id uuid NOT NULL REFERENCES organizations(id),
        payment_instruction_id uuid NOT NULL REFERENCES payment_instructions(id),
        from_status text,
        to_status text NOT NULL,
        actor_ref text NOT NULL,
        erp_reference text,
        reason text,
        created_at timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT ck_payment_status_history_to_valid
            CHECK (to_status IN ('CREATED', 'SENT', 'CONFIRMED', 'FAILED', 'RECONCILED'))
    )
    """,
    "CREATE INDEX ix_payment_status_history_org_payment "
    "ON payment_status_history (org_id, payment_instruction_id, created_at ASC)",
    "GRANT SELECT, INSERT, UPDATE ON payment_instructions TO proofrail_app",
    "GRANT SELECT, INSERT ON payment_status_history TO proofrail_app",
    """
    INSERT INTO public.permissions (key, description) VALUES
        ('payment.create', 'Create and submit payment instructions'),
        ('payment.read', 'Read payment instructions and status history'),
        ('payment.reconcile', 'Reconcile stale sent payments with ERP'),
        ('audit.read', 'Read append-only tenant audit events')
    ON CONFLICT (key) DO NOTHING
    """,
    """
    INSERT INTO public.role_permissions (role_key, permission_key)
    SELECT 'org_admin', p.key
    FROM public.permissions AS p
    WHERE p.key IN ('payment.create', 'payment.read', 'payment.reconcile', 'audit.read')
      AND EXISTS (SELECT 1 FROM public.roles WHERE key = 'org_admin')
    ON CONFLICT DO NOTHING
    """,
)


def _copy_tenant_policy(conn: sa.Connection) -> None:
    row = conn.execute(
        sa.text(
            "SELECT policyname, array_to_string(roles, ','), qual, with_check "
            "FROM pg_policies WHERE schemaname = 'public' AND tablename = 'approvals' "
            "ORDER BY (cmd = 'ALL') DESC, policyname LIMIT 1"
        )
    ).first()
    if row is None:
        raise RuntimeError("approvals has no RLS policy to copy")
    name, roles, qual, check = row
    target = "" if roles in ("", "public") else f" TO {roles}"
    for table in ("payment_instructions", "payment_status_history"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {name} ON {table}{target} USING ({qual}) WITH CHECK ({check or qual})"
        )


def _copy_append_only_triggers(conn: sa.Connection) -> None:
    rows = conn.execute(
        sa.text(
            "SELECT t.tgname, n.nspname || '.' || p.proname, t.tgtype, t.tgnargs "
            "FROM pg_trigger t JOIN pg_proc p ON p.oid = t.tgfoid "
            "JOIN pg_namespace n ON n.oid = p.pronamespace "
            "WHERE t.tgrelid = CAST('public.agent_steps' AS regclass) AND NOT t.tgisinternal "
            "ORDER BY t.tgname"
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
            f"CREATE TRIGGER payment_status_history_append_only_{made} {timing} {events} "
            f"ON payment_status_history FOR EACH {level} EXECUTE FUNCTION {function}()"
        )
        made += 1
    if made == 0:
        raise RuntimeError("no append-only triggers found on agent_steps to copy")


def upgrade() -> None:
    for statement in _STATEMENTS:
        op.execute(statement)
    conn = op.get_bind()
    _copy_tenant_policy(conn)
    _copy_append_only_triggers(conn)


def downgrade() -> None:
    op.execute(
        "DELETE FROM public.role_permissions "
        "WHERE permission_key IN "
        "('payment.create', 'payment.read', 'payment.reconcile', 'audit.read')"
    )
    op.execute(
        "DELETE FROM public.permissions "
        "WHERE key IN ('payment.create', 'payment.read', 'payment.reconcile', 'audit.read')"
    )
    op.execute("DROP TABLE IF EXISTS payment_status_history")
    op.execute("DROP TABLE IF EXISTS payment_instructions")
