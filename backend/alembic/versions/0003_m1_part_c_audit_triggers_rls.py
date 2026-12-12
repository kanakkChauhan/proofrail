"""M1 Part C: audit_events, append-only immutability triggers, proofrail_app role, and RLS.

Revision ID: 0003_m1_part_c
Revises: 0002_m1_part_b
Create Date: 2026-12-13 00:50:00+00:00

Implements Spec §10.0, §10.10, and D-006:
- audit_events table with global sequence `audit_events_seq_seq`
- BEFORE UPDATE OR DELETE and BEFORE TRUNCATE triggers on all 4 append-only tables
- Non-owner, non-superuser role `proofrail_app` (NOLOGIN, NOBYPASSRLS) with least-privilege grants
- ENABLE + FORCE ROW LEVEL SECURITY and fail-closed tenant_isolation policy on all 23 org_id tables
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003_m1_part_c"
down_revision: str | Sequence[str] | None = "0002_m1_part_b"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

GLOBAL_READONLY_TABLES: tuple[str, ...] = (
    "organizations",
    "roles",
    "permissions",
    "role_permissions",
)

MUTABLE_TENANT_TABLES: tuple[str, ...] = (
    "users",
    "user_roles",
    "approval_limits",
    "sessions",
    "service_principals",
    "vendors",
    "vendor_contacts",
    "vendor_bank_accounts",
    "vendor_verification_secrets",
    "bank_change_requests",
    "documents",
    "document_versions",
    "document_pages",
    "emails",
    "purchase_orders",
    "po_lines",
    "goods_receipts",
    "grn_lines",
    "invoices",
)

APPEND_ONLY_TABLES: tuple[str, ...] = (
    "extraction_runs",
    "invoice_versions",
    "invoice_lines",
    "audit_events",
)

ALL_TENANT_TABLES: tuple[str, ...] = MUTABLE_TENANT_TABLES + APPEND_ONLY_TABLES

RLS_POLICY_EXPR = "org_id = NULLIF(current_setting('app.org_id', true), '')::uuid"


def upgrade() -> None:
    # ------------------------------------------------------------------
    # 1. audit_events table + global bigserial-equivalent sequence
    # ------------------------------------------------------------------
    op.execute("CREATE SEQUENCE audit_events_seq_seq")
    op.create_table(
        "audit_events",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "seq",
            sa.BigInteger(),
            server_default=sa.text("nextval('audit_events_seq_seq')"),
            nullable=False,
        ),
        sa.Column("event_type", sa.Text(), nullable=False),
        sa.Column("actor_ref", sa.Text(), nullable=False),
        sa.Column("subject_type", sa.Text(), nullable=False),
        sa.Column("subject_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("caused_by_event_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("request_id", sa.Text(), nullable=False),
        sa.Column("prev_hash", sa.LargeBinary(), nullable=False),
        sa.Column("row_hash", sa.LargeBinary(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "octet_length(prev_hash) = 32",
            name="ck_audit_events_prev_hash_len_32",
        ),
        sa.CheckConstraint(
            "octet_length(row_hash) = 32",
            name="ck_audit_events_row_hash_len_32",
        ),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name="fk_audit_events_org_id_organizations",
        ),
        sa.ForeignKeyConstraint(
            ["caused_by_event_id"],
            ["audit_events.id"],
            name="fk_audit_events_caused_by_event_id_audit_events",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_audit_events"),
        sa.UniqueConstraint("org_id", "seq", name="uq_audit_events_org_id_seq"),
    )
    op.execute("ALTER SEQUENCE audit_events_seq_seq OWNED BY audit_events.seq")
    op.create_index(
        "ix_audit_events_subject_type_subject_id_seq",
        "audit_events",
        ["subject_type", "subject_id", "seq"],
        unique=False,
    )

    # ------------------------------------------------------------------
    # 2. Immutability triggers (UPDATE, DELETE, TRUNCATE) on append-only tables
    # ------------------------------------------------------------------
    op.execute(
        """
        CREATE OR REPLACE FUNCTION proofrail_block_append_only_mutation()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
            RAISE EXCEPTION 'Table % is append-only; % is not permitted', TG_TABLE_NAME, TG_OP;
        END;
        $$;
        """
    )
    for table in APPEND_ONLY_TABLES:
        op.execute(
            f"""
            CREATE TRIGGER trg_{table}_block_mutation
            BEFORE UPDATE OR DELETE ON {table}
            FOR EACH ROW
            EXECUTE FUNCTION proofrail_block_append_only_mutation();
            """
        )
        op.execute(
            f"""
            CREATE TRIGGER trg_{table}_block_truncate
            BEFORE TRUNCATE ON {table}
            FOR EACH STATEMENT
            EXECUTE FUNCTION proofrail_block_append_only_mutation();
            """
        )

    # ------------------------------------------------------------------
    # 3. Non-owner, non-superuser role `proofrail_app` (idempotent) + grants
    # ------------------------------------------------------------------
    op.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'proofrail_app') THEN
                CREATE ROLE proofrail_app NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
            END IF;
        END
        $$;
        """
    )
    op.execute("GRANT USAGE ON SCHEMA public TO proofrail_app")
    for table in GLOBAL_READONLY_TABLES:
        op.execute(f"GRANT SELECT ON TABLE public.{table} TO proofrail_app")
    for table in MUTABLE_TENANT_TABLES:
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.{table} TO proofrail_app")
    for table in APPEND_ONLY_TABLES:
        op.execute(f"GRANT SELECT, INSERT ON TABLE public.{table} TO proofrail_app")
    op.execute("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO proofrail_app")

    # ------------------------------------------------------------------
    # 4. Row-Level Security (ENABLE + FORCE) on all 23 tenant tables
    # ------------------------------------------------------------------
    for table in ALL_TENANT_TABLES:
        op.execute(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE public.{table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"""
            CREATE POLICY tenant_isolation ON public.{table}
            USING ({RLS_POLICY_EXPR})
            WITH CHECK ({RLS_POLICY_EXPR});
            """
        )


def downgrade() -> None:
    # 1. Remove RLS policies and disable RLS
    for table in reversed(ALL_TENANT_TABLES):
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON public.{table}")
        op.execute(f"ALTER TABLE public.{table} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE public.{table} DISABLE ROW LEVEL SECURITY")

    # 2. Remove immutability triggers and function
    for table in reversed(APPEND_ONLY_TABLES):
        op.execute(f"DROP TRIGGER IF EXISTS trg_{table}_block_truncate ON public.{table}")
        op.execute(f"DROP TRIGGER IF EXISTS trg_{table}_block_mutation ON public.{table}")
    op.execute("DROP FUNCTION IF EXISTS proofrail_block_append_only_mutation()")

    # 3. Revoke all grants from proofrail_app before dropping objects/role
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'proofrail_app') THEN
                REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public FROM proofrail_app;
                REVOKE ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA public FROM proofrail_app;
                REVOKE USAGE ON SCHEMA public FROM proofrail_app;
            END IF;
        END
        $$;
        """
    )

    # 4. Drop audit_events and sequence, then drop proofrail_app role
    op.drop_index("ix_audit_events_subject_type_subject_id_seq", table_name="audit_events")
    op.drop_table("audit_events")
    op.execute("DROP SEQUENCE IF EXISTS audit_events_seq_seq")
    op.execute("DROP ROLE IF EXISTS proofrail_app")
