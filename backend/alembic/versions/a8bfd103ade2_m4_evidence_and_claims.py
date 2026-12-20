"""m4 evidence and claims

Revision ID: a8bfd103ade2
Revises: 0005_m2_part_c
Create Date: 2026-12-20 14:19:57.937111
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a8bfd103ade2"
down_revision: str | Sequence[str] | None = "0005_m2_part_c"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_STATEMENTS = (
    """
    CREATE TABLE evidence (
        id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        org_id uuid NOT NULL REFERENCES organizations(id),
        invoice_id uuid NOT NULL REFERENCES invoices(id),
        document_version_id uuid NOT NULL REFERENCES document_versions(id),
        extraction_run_id uuid NOT NULL REFERENCES extraction_runs(id),
        field text NOT NULL,
        line_no integer,
        raw_text text NOT NULL,
        anchor_status text NOT NULL,
        page_no integer,
        box jsonb,
        created_at timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT evidence_anchor_status_check
            CHECK (anchor_status IN ('anchored', 'ambiguous', 'unanchored')),
        CONSTRAINT evidence_anchored_needs_location
            CHECK (anchor_status <> 'anchored' OR (page_no IS NOT NULL AND box IS NOT NULL)),
        CONSTRAINT evidence_box_is_four_numbers
            CHECK (box IS NULL OR (jsonb_typeof(box) = 'array' AND jsonb_array_length(box) = 4))
    )
    """,
    "CREATE UNIQUE INDEX evidence_run_field_line_key "
    "ON evidence (extraction_run_id, field, (COALESCE(line_no, 0)))",
    "CREATE INDEX evidence_invoice_idx ON evidence (org_id, invoice_id)",
    """
    CREATE TABLE claims (
        id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        org_id uuid NOT NULL REFERENCES organizations(id),
        invoice_id uuid NOT NULL REFERENCES invoices(id),
        evidence_id uuid NOT NULL REFERENCES evidence(id),
        field text NOT NULL,
        line_no integer,
        value_raw text NOT NULL,
        anchor_status text NOT NULL,
        status text NOT NULL DEFAULT 'valid',
        evidence_epoch bigint NOT NULL,
        invalidated_at timestamptz,
        invalidated_reason text,
        created_at timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT claims_status_check CHECK (status IN ('valid', 'invalidated')),
        CONSTRAINT claims_anchor_status_check
            CHECK (anchor_status IN ('anchored', 'ambiguous', 'unanchored')),
        CONSTRAINT claims_invalidation_consistent CHECK (
            (status = 'valid' AND invalidated_at IS NULL)
            OR (status = 'invalidated' AND invalidated_at IS NOT NULL
                AND invalidated_reason IS NOT NULL)
        )
    )
    """,
    "CREATE UNIQUE INDEX claims_evidence_key ON claims (evidence_id)",
    "CREATE INDEX claims_invoice_valid_idx ON claims (org_id, invoice_id) WHERE status = 'valid'",
    "GRANT SELECT, INSERT ON evidence TO proofrail_app",
    "GRANT SELECT, INSERT, UPDATE ON claims TO proofrail_app",
)


def _copy_tenant_policy(conn: sa.Connection) -> None:
    """Give the new tables the same RLS policy as extraction_runs."""
    row = conn.execute(
        sa.text(
            "SELECT policyname, array_to_string(roles, ','), qual, with_check "
            "FROM pg_policies WHERE schemaname = 'public' AND tablename = 'extraction_runs' "
            "ORDER BY (cmd = 'ALL') DESC, policyname LIMIT 1"
        )
    ).first()
    if row is None:
        raise RuntimeError("extraction_runs has no RLS policy to copy")
    name, roles, qual, check = row
    target = "" if roles in ("", "public") else f" TO {roles}"
    for table in ("evidence", "claims"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {name} ON {table}{target} USING ({qual}) WITH CHECK ({check or qual})"
        )


def _copy_append_only_triggers(conn: sa.Connection) -> None:
    """evidence is append-only: copy the UPDATE/DELETE/TRUNCATE guards of extraction_runs."""
    rows = conn.execute(
        sa.text(
            "SELECT t.tgname, n.nspname || '.' || p.proname, t.tgtype, t.tgnargs "
            "FROM pg_trigger t JOIN pg_proc p ON p.oid = t.tgfoid "
            "JOIN pg_namespace n ON n.oid = p.pronamespace "
            "WHERE t.tgrelid = CAST('public.extraction_runs' AS regclass) AND NOT t.tgisinternal "
            "ORDER BY t.tgname"
        )
    ).all()
    made = 0
    for _name, function, tgtype, nargs in rows:
        if tgtype & 4 or nargs:  # skip INSERT triggers and triggers with arguments
            continue
        events = " OR ".join(
            e for bit, e in ((8, "DELETE"), (16, "UPDATE"), (32, "TRUNCATE")) if tgtype & bit
        )
        timing = "BEFORE" if tgtype & 2 else "AFTER"
        level = "ROW" if tgtype & 1 else "STATEMENT"
        op.execute(
            f"CREATE TRIGGER evidence_append_only_{made} {timing} {events} "
            f"ON evidence FOR EACH {level} EXECUTE FUNCTION {function}()"
        )
        made += 1
    if made == 0:
        raise RuntimeError("no append-only triggers found on extraction_runs to copy")


def upgrade() -> None:
    for statement in _STATEMENTS:
        op.execute(statement)
    conn = op.get_bind()
    _copy_tenant_policy(conn)
    _copy_append_only_triggers(conn)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS claims")
    op.execute("DROP TABLE IF EXISTS evidence")
