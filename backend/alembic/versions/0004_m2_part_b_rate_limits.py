"""M2 Part B: rate_limits table for Postgres-backed login rate limiting and lockout.

Revision ID: 0004_m2_part_b
Revises: 0003_m1_part_c
Create Date: 2026-12-13 14:40:00+00:00

Adds one tenant table (Spec section 10 has no rate-limit table; D-009):
- bucket_key stores a SHA-256 hex digest of the normalized email or IP, never raw values
- ENABLE + FORCE ROW LEVEL SECURITY with the same fail-closed tenant_isolation policy
- explicit least-privilege GRANT to proofrail_app (SELECT, INSERT, UPDATE, DELETE)
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004_m2_part_b"
down_revision: str | Sequence[str] | None = "0003_m1_part_c"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

RLS_POLICY_EXPR = "org_id = NULLIF(current_setting('app.org_id', true), '')::uuid"


def upgrade() -> None:
    op.create_table(
        "rate_limits",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("scope", sa.Text(), nullable=False),
        sa.Column("bucket_key", sa.Text(), nullable=False),
        sa.Column("window_started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True),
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
        sa.PrimaryKeyConstraint("id", name="pk_rate_limits"),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name="fk_rate_limits_org_id_organizations",
        ),
        sa.UniqueConstraint(
            "org_id",
            "scope",
            "bucket_key",
            name="uq_rate_limits_org_id_scope_bucket_key",
        ),
        sa.CheckConstraint(
            "scope IN ('login_user', 'login_ip')",
            name="ck_rate_limits_scope_valid",
        ),
        sa.CheckConstraint("attempts >= 0", name="ck_rate_limits_attempts_non_negative"),
    )
    op.create_index("ix_rate_limits_locked_until", "rate_limits", ["locked_until"])

    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.rate_limits TO proofrail_app")
    op.execute("ALTER TABLE public.rate_limits ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE public.rate_limits FORCE ROW LEVEL SECURITY")
    op.execute(
        f"""
        CREATE POLICY tenant_isolation ON public.rate_limits
        USING ({RLS_POLICY_EXPR})
        WITH CHECK ({RLS_POLICY_EXPR});
        """
    )


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS tenant_isolation ON public.rate_limits")
    op.execute("ALTER TABLE public.rate_limits NO FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE public.rate_limits DISABLE ROW LEVEL SECURITY")
    op.execute("REVOKE ALL ON TABLE public.rate_limits FROM proofrail_app")
    op.drop_index("ix_rate_limits_locked_until", table_name="rate_limits")
    op.drop_table("rate_limits")
