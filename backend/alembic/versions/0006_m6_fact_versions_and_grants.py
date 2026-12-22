"""M6: fact_versions table, deferred vendor/bank FKs, and narrowed invoices UPDATE grants.

Revision ID: 0006_m6_fact_versions
Revises: a8bfd103ade2
Create Date: 2026-12-22 13:45:00+00:00

- Creates append-only tenant table `fact_versions` with ENABLE+FORCE RLS,
  `tenant_isolation`, `proofrail_block_append_only_mutation()` triggers
  (UPDATE/DELETE/TRUNCATE), and SELECT/INSERT-only grants for `proofrail_app`.
- Wires deferred FKs from D-003 / D-014:
  - vendor_bank_accounts.fact_version_id -> fact_versions(id)
  - bank_change_requests.claim_fact_version_id -> fact_versions(id)
- Narrows `proofrail_app` UPDATE on `public.invoices` to mutable columns only:
  (vendor_id, po_id, status, current_version_id, row_version, evidence_epoch).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0006_m6_fact_versions"
down_revision: str | Sequence[str] | None = "a8bfd103ade2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

RLS_POLICY_EXPR = "org_id = NULLIF(current_setting('app.org_id', true), '')::uuid"
FACT_ENTITY_TYPES_SQL = "'vendor', 'vendor_bank_account', 'vendor_contact', 'invoice', 'policy'"
FACT_STATUSES_SQL = "'proposed', 'verified', 'superseded', 'revoked'"
INVOICE_MUTABLE_COLS = "vendor_id, po_id, status, current_version_id, row_version, evidence_epoch"


def upgrade() -> None:
    op.create_table(
        "fact_versions",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("entity_type", sa.Text(), nullable=False),
        sa.Column("entity_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("fact_key", sa.Text(), nullable=False),
        sa.Column("version_no", sa.Integer(), nullable=False),
        sa.Column("value_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("evidence_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("supersedes_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("created_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_fact_versions"),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name="fk_fact_versions_org_id_organizations",
        ),
        sa.ForeignKeyConstraint(
            ["evidence_id"],
            ["evidence.id"],
            name="fk_fact_versions_evidence_id_evidence",
        ),
        sa.ForeignKeyConstraint(
            ["supersedes_id"],
            ["fact_versions.id"],
            name="fk_fact_versions_supersedes_id_fact_versions",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name="fk_fact_versions_created_by_users",
        ),
        sa.UniqueConstraint(
            "org_id",
            "entity_type",
            "entity_id",
            "fact_key",
            "version_no",
            name="uq_fact_versions_entity_key_version",
        ),
        sa.CheckConstraint(
            f"entity_type IN ({FACT_ENTITY_TYPES_SQL})",
            name="ck_fact_versions_entity_type_valid",
        ),
        sa.CheckConstraint("version_no >= 1", name="ck_fact_versions_version_no_positive"),
        sa.CheckConstraint(
            f"status IN ({FACT_STATUSES_SQL})",
            name="ck_fact_versions_status_valid",
        ),
    )
    op.create_index(
        "ix_fact_versions_entity",
        "fact_versions",
        ["org_id", "entity_type", "entity_id", "fact_key"],
    )

    op.execute(
        """
        CREATE TRIGGER trg_fact_versions_block_mutation
        BEFORE UPDATE OR DELETE ON public.fact_versions
        FOR EACH ROW
        EXECUTE FUNCTION proofrail_block_append_only_mutation();
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_fact_versions_block_truncate
        BEFORE TRUNCATE ON public.fact_versions
        FOR EACH STATEMENT
        EXECUTE FUNCTION proofrail_block_append_only_mutation();
        """
    )

    op.execute("GRANT SELECT, INSERT ON TABLE public.fact_versions TO proofrail_app")
    op.execute("ALTER TABLE public.fact_versions ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE public.fact_versions FORCE ROW LEVEL SECURITY")
    op.execute(
        f"""
        CREATE POLICY tenant_isolation ON public.fact_versions
        USING ({RLS_POLICY_EXPR})
        WITH CHECK ({RLS_POLICY_EXPR});
        """
    )

    op.create_foreign_key(
        "fk_vendor_bank_accounts_fact_version_id_fact_versions",
        "vendor_bank_accounts",
        "fact_versions",
        ["fact_version_id"],
        ["id"],
    )
    op.create_foreign_key(
        "fk_bank_change_requests_claim_fact_version_id_fact_versions",
        "bank_change_requests",
        "fact_versions",
        ["claim_fact_version_id"],
        ["id"],
    )

    op.execute("REVOKE UPDATE ON TABLE public.invoices FROM proofrail_app")
    op.execute(f"GRANT UPDATE ({INVOICE_MUTABLE_COLS}) ON TABLE public.invoices TO proofrail_app")


def downgrade() -> None:
    op.execute("REVOKE UPDATE ON TABLE public.invoices FROM proofrail_app")
    op.execute("GRANT UPDATE ON TABLE public.invoices TO proofrail_app")

    op.drop_constraint(
        "fk_bank_change_requests_claim_fact_version_id_fact_versions",
        "bank_change_requests",
        type_="foreignkey",
    )
    op.drop_constraint(
        "fk_vendor_bank_accounts_fact_version_id_fact_versions",
        "vendor_bank_accounts",
        type_="foreignkey",
    )

    op.execute("DROP POLICY IF EXISTS tenant_isolation ON public.fact_versions")
    op.execute("ALTER TABLE public.fact_versions NO FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE public.fact_versions DISABLE ROW LEVEL SECURITY")
    op.execute("REVOKE ALL ON TABLE public.fact_versions FROM proofrail_app")
    op.execute("DROP TRIGGER IF EXISTS trg_fact_versions_block_truncate ON public.fact_versions")
    op.execute("DROP TRIGGER IF EXISTS trg_fact_versions_block_mutation ON public.fact_versions")
    op.drop_index("ix_fact_versions_entity", table_name="fact_versions")
    op.drop_table("fact_versions")
