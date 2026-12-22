"""M5: policy_documents, append-only policy_chunks (FTS + pg_trgm), and policy evidence support.

Revision ID: 0007_m5_policies
Revises: 0006_m6_fact_versions
Create Date: 2026-12-22 14:00:00+00:00

- Creates `policy_documents` (versioned, one active per org+code, RLS + grants).
- Creates append-only `policy_chunks` with generated `content_tsv` (FTS GIN) and
  `gin_trgm_ops` index on `content`, RLS, `proofrail_block_append_only_mutation()`
  triggers (UPDATE/DELETE/TRUNCATE), and SELECT/INSERT-only grants to `proofrail_app`.
- Extends `evidence` with nullable `policy_chunk_id -> policy_chunks(id)` so
  policy citations can be stored as anchored evidence + claims.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0007_m5_policies"
down_revision: str | Sequence[str] | None = "0006_m6_fact_versions"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

RLS_POLICY_EXPR = "org_id = NULLIF(current_setting('app.org_id', true), '')::uuid"
POLICY_STATUSES_SQL = "'active', 'superseded', 'archived'"


def upgrade() -> None:
    op.create_table(
        "policy_documents",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("code", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("version_no", sa.Integer(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column(
            "effective_from",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("effective_to", sa.DateTime(timezone=True), nullable=True),
        sa.Column("content_sha256", sa.LargeBinary(), nullable=False),
        sa.Column("body_text", sa.Text(), nullable=False),
        sa.Column(
            "rules_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("created_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_policy_documents"),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name="fk_policy_documents_org_id_organizations",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name="fk_policy_documents_created_by_users",
        ),
        sa.UniqueConstraint(
            "org_id",
            "code",
            "version_no",
            name="uq_policy_documents_org_code_ver",
        ),
        sa.CheckConstraint("version_no >= 1", name="ck_policy_documents_version_no_positive"),
        sa.CheckConstraint(
            f"status IN ({POLICY_STATUSES_SQL})",
            name="ck_policy_documents_status_valid",
        ),
        sa.CheckConstraint(
            "octet_length(content_sha256) = 32",
            name="ck_policy_documents_sha256_len_32",
        ),
    )
    op.create_index(
        "ix_policy_documents_one_active",
        "policy_documents",
        ["org_id", "code"],
        unique=True,
        postgresql_where=sa.text("status = 'active'"),
    )

    op.create_table(
        "policy_chunks",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("policy_document_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("chunk_no", sa.Integer(), nullable=False),
        sa.Column("section_heading", sa.Text(), nullable=False),
        sa.Column("citation_ref", sa.Text(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("char_start", sa.Integer(), nullable=False),
        sa.Column("char_end", sa.Integer(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_policy_chunks"),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name="fk_policy_chunks_org_id_organizations",
        ),
        sa.ForeignKeyConstraint(
            ["policy_document_id"],
            ["policy_documents.id"],
            name="fk_policy_chunks_policy_document_id_policy_documents",
        ),
        sa.UniqueConstraint(
            "policy_document_id",
            "chunk_no",
            name="uq_policy_chunks_doc_chunk_no",
        ),
        sa.CheckConstraint("chunk_no >= 1", name="ck_policy_chunks_chunk_no_positive"),
        sa.CheckConstraint(
            "char_start >= 0 AND char_end > char_start",
            name="ck_policy_chunks_char_range",
        ),
    )

    # Generated FTS vector + GIN FTS and pg_trgm indexes
    op.execute(
        """
        ALTER TABLE public.policy_chunks
        ADD COLUMN content_tsv tsvector
        GENERATED ALWAYS AS (
            to_tsvector('english', coalesce(section_heading, '') || ' ' || content)
        ) STORED
        """
    )
    op.execute(
        "CREATE INDEX ix_policy_chunks_content_tsv ON public.policy_chunks USING gin (content_tsv)"
    )
    op.execute(
        "CREATE INDEX ix_policy_chunks_content_trgm "
        "ON public.policy_chunks USING gin (content gin_trgm_ops)"
    )

    # Append-only triggers on policy_chunks
    op.execute(
        """
        CREATE TRIGGER trg_policy_chunks_block_mutation
        BEFORE UPDATE OR DELETE ON public.policy_chunks
        FOR EACH ROW
        EXECUTE FUNCTION proofrail_block_append_only_mutation();
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_policy_chunks_block_truncate
        BEFORE TRUNCATE ON public.policy_chunks
        FOR EACH STATEMENT
        EXECUTE FUNCTION proofrail_block_append_only_mutation();
        """
    )

    # Grants + ENABLE/FORCE RLS
    op.execute("GRANT SELECT, INSERT, UPDATE ON TABLE public.policy_documents TO proofrail_app")
    op.execute("GRANT SELECT, INSERT ON TABLE public.policy_chunks TO proofrail_app")
    for table in ("policy_documents", "policy_chunks"):
        op.execute(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE public.{table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"""
            CREATE POLICY tenant_isolation ON public.{table}
            USING ({RLS_POLICY_EXPR})
            WITH CHECK ({RLS_POLICY_EXPR});
            """
        )

    # Extend evidence to store anchored policy citations alongside extraction evidence
    op.execute(
        "ALTER TABLE public.evidence "
        "ADD COLUMN policy_chunk_id uuid NULL REFERENCES public.policy_chunks(id)"
    )
    op.execute("ALTER TABLE public.evidence ALTER COLUMN document_version_id DROP NOT NULL")
    op.execute("ALTER TABLE public.evidence ALTER COLUMN extraction_run_id DROP NOT NULL")
    op.execute(
        """
        ALTER TABLE public.evidence
        ADD CONSTRAINT ck_evidence_source_consistent
        CHECK (
            (policy_chunk_id IS NOT NULL)
            OR (document_version_id IS NOT NULL AND extraction_run_id IS NOT NULL)
        )
        """
    )
    op.execute("ALTER TABLE public.evidence DROP CONSTRAINT evidence_anchored_needs_location")
    op.execute(
        """
        ALTER TABLE public.evidence
        ADD CONSTRAINT evidence_anchored_needs_location
        CHECK (
            anchor_status <> 'anchored'
            OR (page_no IS NOT NULL AND box IS NOT NULL)
            OR policy_chunk_id IS NOT NULL
        )
        """
    )
    op.execute(
        "CREATE INDEX ix_evidence_policy_chunk "
        "ON public.evidence (org_id, invoice_id, policy_chunk_id) "
        "WHERE policy_chunk_id IS NOT NULL"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_evidence_policy_chunk")
    op.execute("ALTER TABLE public.evidence DROP CONSTRAINT evidence_anchored_needs_location")
    op.execute(
        """
        ALTER TABLE public.evidence
        ADD CONSTRAINT evidence_anchored_needs_location
        CHECK (anchor_status <> 'anchored' OR (page_no IS NOT NULL AND box IS NOT NULL))
        """
    )
    op.execute("ALTER TABLE public.evidence DROP CONSTRAINT ck_evidence_source_consistent")
    op.execute("ALTER TABLE public.evidence ALTER COLUMN extraction_run_id SET NOT NULL")
    op.execute("ALTER TABLE public.evidence ALTER COLUMN document_version_id SET NOT NULL")
    op.execute("ALTER TABLE public.evidence DROP COLUMN policy_chunk_id")

    for table in ("policy_chunks", "policy_documents"):
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON public.{table}")
        op.execute(f"ALTER TABLE public.{table} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE public.{table} DISABLE ROW LEVEL SECURITY")
        op.execute(f"REVOKE ALL ON TABLE public.{table} FROM proofrail_app")

    op.execute("DROP TRIGGER IF EXISTS trg_policy_chunks_block_truncate ON public.policy_chunks")
    op.execute("DROP TRIGGER IF EXISTS trg_policy_chunks_block_mutation ON public.policy_chunks")
    op.execute("DROP INDEX IF EXISTS ix_policy_chunks_content_trgm")
    op.execute("DROP INDEX IF EXISTS ix_policy_chunks_content_tsv")
    op.drop_table("policy_chunks")
    op.drop_index("ix_policy_documents_one_active", table_name="policy_documents")
    op.drop_table("policy_documents")
