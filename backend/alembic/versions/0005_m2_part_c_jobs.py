"""M2 Part C: jobs table and the narrow claim_next_job SECURITY DEFINER function.

Revision ID: 0005_m2_part_c
Revises: 0004_m2_part_b
Create Date: 2026-12-13 15:30:00+00:00

- jobs: leased Postgres queue (Spec section 10.7); org_id added, with RLS (D-010)
- partial unique index on (org_id, kind, dedupe_key) while queued or running
- claim_next_job: the only cross-org operation. SECURITY DEFINER, fixed search_path,
  EXECUTE revoked from PUBLIC and granted only to proofrail_app, minimal columns returned.
  FOR UPDATE SKIP LOCKED prevents double claims; expired leases are reclaimed; a job whose
  lease expired with no attempts left is marked dead.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0005_m2_part_c"
down_revision: str | Sequence[str] | None = "0004_m2_part_b"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

RLS_POLICY_EXPR = "org_id = NULLIF(current_setting('app.org_id', true), '')::uuid"

CLAIM_FUNCTION_SQL = """
CREATE OR REPLACE FUNCTION public.claim_next_job(
    p_worker_id text,
    p_lease_seconds integer,
    p_kinds text[] DEFAULT NULL
)
RETURNS TABLE (job_id uuid, job_org_id uuid, job_kind text)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
DECLARE
    v_id uuid;
BEGIN
    WITH exhausted AS (
        SELECT j.id
          FROM public.jobs AS j
         WHERE j.state = 'running'
           AND j.locked_until < now()
           AND j.attempts >= j.max_attempts
           AND (p_kinds IS NULL OR j.kind = ANY (p_kinds))
           FOR UPDATE SKIP LOCKED
    )
    UPDATE public.jobs AS t
       SET state = 'dead',
           locked_by = NULL,
           locked_until = NULL,
           last_error = 'lease expired after final attempt',
           updated_at = now()
      FROM exhausted
     WHERE t.id = exhausted.id;

    SELECT j.id
      INTO v_id
      FROM public.jobs AS j
     WHERE ((j.state = 'queued' AND j.run_at <= now())
            OR (j.state = 'running' AND j.locked_until < now()))
       AND (p_kinds IS NULL OR j.kind = ANY (p_kinds))
     ORDER BY j.run_at, j.created_at
     LIMIT 1
       FOR UPDATE SKIP LOCKED;

    IF v_id IS NULL THEN
        RETURN;
    END IF;

    UPDATE public.jobs AS t
       SET state = 'running',
           attempts = t.attempts + 1,
           locked_by = p_worker_id,
           locked_until = now() + make_interval(secs => p_lease_seconds),
           updated_at = now()
     WHERE t.id = v_id
    RETURNING t.id, t.org_id, t.kind INTO job_id, job_org_id, job_kind;

    RETURN NEXT;
END
$$;
"""


def upgrade() -> None:
    op.create_table(
        "jobs",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column(
            "payload",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("state", sa.Text(), server_default=sa.text("'queued'"), nullable=False),
        sa.Column(
            "run_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("max_attempts", sa.Integer(), server_default=sa.text("5"), nullable=False),
        sa.Column("locked_by", sa.Text(), nullable=True),
        sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("dedupe_key", sa.Text(), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_jobs"),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name="fk_jobs_org_id_organizations",
        ),
        sa.CheckConstraint(
            "state IN ('queued', 'running', 'done', 'failed', 'dead')",
            name="ck_jobs_state_valid",
        ),
        sa.CheckConstraint("attempts >= 0", name="ck_jobs_attempts_non_negative"),
        sa.CheckConstraint("max_attempts >= 1", name="ck_jobs_max_attempts_positive"),
    )
    op.create_index("ix_jobs_state_run_at", "jobs", ["state", "run_at"])
    op.create_index(
        "ix_jobs_dedupe_active",
        "jobs",
        ["org_id", "kind", "dedupe_key"],
        unique=True,
        postgresql_where=sa.text("dedupe_key IS NOT NULL AND state IN ('queued', 'running')"),
    )

    op.execute("GRANT SELECT, INSERT, UPDATE ON TABLE public.jobs TO proofrail_app")
    op.execute("ALTER TABLE public.jobs ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE public.jobs FORCE ROW LEVEL SECURITY")
    op.execute(
        f"""
        CREATE POLICY tenant_isolation ON public.jobs
        USING ({RLS_POLICY_EXPR})
        WITH CHECK ({RLS_POLICY_EXPR});
        """
    )

    op.execute(CLAIM_FUNCTION_SQL)
    op.execute("REVOKE ALL ON FUNCTION public.claim_next_job(text, integer, text[]) FROM PUBLIC")
    op.execute(
        "GRANT EXECUTE ON FUNCTION public.claim_next_job(text, integer, text[]) TO proofrail_app"
    )


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS public.claim_next_job(text, integer, text[])")
    op.execute("DROP POLICY IF EXISTS tenant_isolation ON public.jobs")
    op.execute("ALTER TABLE public.jobs NO FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE public.jobs DISABLE ROW LEVEL SECURITY")
    op.execute("REVOKE ALL ON TABLE public.jobs FROM proofrail_app")
    op.drop_index("ix_jobs_dedupe_active", table_name="jobs")
    op.drop_index("ix_jobs_state_run_at", table_name="jobs")
    op.drop_table("jobs")
