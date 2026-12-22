"""m8 approvals and deferred bank_change_requests fk

Revision ID: 0009_m8_approvals
Revises: 0008_m7_agent
Create Date: 2026-12-22 15:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009_m8_approvals"
down_revision: str | Sequence[str] | None = "0008_m7_agent"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_STATEMENTS = (
    """
    CREATE TABLE approvals (
        id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        org_id uuid NOT NULL REFERENCES organizations(id),
        invoice_id uuid NOT NULL REFERENCES invoices(id),
        evidence_epoch bigint NOT NULL,
        required_role text NOT NULL,
        min_approvals integer NOT NULL DEFAULT 1,
        policy_citation_ref text,
        policy_claim_ids jsonb NOT NULL DEFAULT '[]'::jsonb,
        status text NOT NULL DEFAULT 'pending',
        created_by uuid REFERENCES users(id),
        decided_at timestamptz,
        created_at timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT approvals_status_check
            CHECK (status IN ('pending', 'approved', 'rejected', 'superseded')),
        CONSTRAINT approvals_min_approvals_positive
            CHECK (min_approvals >= 1)
    )
    """,
    "CREATE UNIQUE INDEX approvals_invoice_epoch_active_key "
    "ON approvals (org_id, invoice_id, evidence_epoch) "
    "WHERE status IN ('pending', 'approved')",
    "CREATE INDEX approvals_org_status_idx ON approvals (org_id, status, created_at DESC)",
    """
    CREATE TABLE approval_decisions (
        id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        org_id uuid NOT NULL REFERENCES organizations(id),
        approval_id uuid NOT NULL REFERENCES approvals(id),
        invoice_id uuid NOT NULL REFERENCES invoices(id),
        evidence_epoch bigint NOT NULL,
        actor_type text NOT NULL,
        actor_user_id uuid REFERENCES users(id),
        actor_ref text NOT NULL,
        decision text NOT NULL,
        reason text,
        created_at timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT approval_decisions_actor_type_check
            CHECK (actor_type IN ('human', 'agent', 'system')),
        CONSTRAINT approval_decisions_decision_check
            CHECK (decision IN ('approved', 'rejected')),
        CONSTRAINT approval_decisions_human_needs_user
            CHECK (actor_type <> 'human' OR actor_user_id IS NOT NULL),
        CONSTRAINT approval_decisions_agent_cannot_approve
            CHECK (actor_type <> 'agent' OR decision = 'rejected')
    )
    """,
    "CREATE UNIQUE INDEX approval_decisions_unique_human_key "
    "ON approval_decisions (approval_id, actor_user_id) "
    "WHERE actor_user_id IS NOT NULL",
    "CREATE INDEX approval_decisions_approval_idx ON approval_decisions (org_id, approval_id)",
    "GRANT SELECT, INSERT, UPDATE ON approvals TO proofrail_app",
    "GRANT SELECT, INSERT ON approval_decisions TO proofrail_app",
    """
    ALTER TABLE bank_change_requests
        ADD CONSTRAINT fk_bank_change_requests_approval_id_approvals
        FOREIGN KEY (approval_id) REFERENCES approvals(id)
    """,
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
    for table in ("approvals", "approval_decisions"):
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
            f"CREATE TRIGGER approval_decisions_append_only_{made} {timing} {events} "
            f"ON approval_decisions FOR EACH {level} EXECUTE FUNCTION {function}()"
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
        "ALTER TABLE bank_change_requests "
        "DROP CONSTRAINT IF EXISTS fk_bank_change_requests_approval_id_approvals"
    )
    op.execute("DROP TABLE IF EXISTS approval_decisions")
    op.execute("DROP TABLE IF EXISTS approvals")
