"""M7: agent_runs, append-only agent_steps, and non-executing agent_proposals.

Revision ID: 0008_m7_agent
Revises: 0007_m5_policies
Create Date: 2026-12-22 14:15:00+00:00

- Creates `agent_runs`, append-only `agent_steps`, and `agent_proposals`.
- Enables and forces tenant RLS (`tenant_isolation`) on all three tables.
- Grants least-privilege access to `proofrail_app`:
  - `agent_runs`: SELECT, INSERT, UPDATE
  - `agent_steps`: SELECT, INSERT only + append-only triggers (UPDATE/DELETE/TRUNCATE)
  - `agent_proposals`: SELECT, INSERT, UPDATE
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0008_m7_agent"
down_revision: str | Sequence[str] | None = "0007_m5_policies"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

RLS_POLICY_EXPR = "org_id = NULLIF(current_setting('app.org_id', true), '')::uuid"
AGENT_RUN_STATUSES_SQL = "'running', 'completed', 'failed', 'budget_exceeded'"
AGENT_STEP_TYPES_SQL = "'tool_call', 'proposal', 'refusal', 'error'"
AGENT_STEP_STATUSES_SQL = "'succeeded', 'blocked', 'failed'"
AGENT_PROPOSAL_TYPES_SQL = (
    "'route_to_exception', 'request_human_review', "
    "'recommend_ready_for_payment', 'flag_bank_change_risk', 'request_missing_evidence'"
)
AGENT_GUARD_STATUSES_SQL = "'verified_grounded', 'blocked_ungrounded', 'blocked_policy_missing'"
AGENT_PROPOSAL_STATUSES_SQL = (
    "'proposed', 'approved', 'rejected', 'blocked_ungrounded', 'superseded'"
)


def upgrade() -> None:
    op.create_table(
        "agent_runs",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("invoice_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("evidence_epoch", sa.BigInteger(), nullable=False),
        sa.Column("model_id", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("step_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("max_steps", sa.Integer(), server_default=sa.text("6"), nullable=False),
        sa.Column("input_tokens", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("output_tokens", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("cost_micro_usd", sa.BigInteger(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "budget_cap_micro_usd",
            sa.BigInteger(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column("error_code", sa.Text(), nullable=True),
        sa.Column("final_summary", sa.Text(), nullable=True),
        sa.Column("created_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "started_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_agent_runs"),
        sa.ForeignKeyConstraint(["org_id"], ["organizations.id"], name="fk_agent_runs_org_id"),
        sa.ForeignKeyConstraint(["invoice_id"], ["invoices.id"], name="fk_agent_runs_invoice_id"),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], name="fk_agent_runs_created_by"),
        sa.CheckConstraint(
            f"status IN ({AGENT_RUN_STATUSES_SQL})",
            name="ck_agent_runs_status_valid",
        ),
        sa.CheckConstraint("step_count >= 0", name="ck_agent_runs_step_count_nonneg"),
        sa.CheckConstraint(
            "max_steps >= 1 AND max_steps <= 20",
            name="ck_agent_runs_max_steps_range",
        ),
        sa.CheckConstraint(
            "input_tokens >= 0 AND output_tokens >= 0",
            name="ck_agent_runs_tokens_nonneg",
        ),
        sa.CheckConstraint(
            "cost_micro_usd >= 0 AND budget_cap_micro_usd >= 0",
            name="ck_agent_runs_cost_nonneg",
        ),
    )
    op.create_index("ix_agent_runs_org_invoice", "agent_runs", ["org_id", "invoice_id"])

    op.create_table(
        "agent_steps",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("agent_run_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("step_no", sa.Integer(), nullable=False),
        sa.Column("step_type", sa.Text(), nullable=False),
        sa.Column("tool_name", sa.Text(), nullable=True),
        sa.Column(
            "args_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "output_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("error_code", sa.Text(), nullable=True),
        sa.Column("input_tokens", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("output_tokens", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("cost_micro_usd", sa.BigInteger(), server_default=sa.text("0"), nullable=False),
        sa.Column("latency_ms", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_agent_steps"),
        sa.ForeignKeyConstraint(["org_id"], ["organizations.id"], name="fk_agent_steps_org_id"),
        sa.ForeignKeyConstraint(
            ["agent_run_id"],
            ["agent_runs.id"],
            name="fk_agent_steps_agent_run_id",
        ),
        sa.UniqueConstraint("agent_run_id", "step_no", name="uq_agent_steps_run_step_no"),
        sa.CheckConstraint("step_no >= 1", name="ck_agent_steps_step_no_positive"),
        sa.CheckConstraint(
            f"step_type IN ({AGENT_STEP_TYPES_SQL})",
            name="ck_agent_steps_step_type_valid",
        ),
        sa.CheckConstraint(
            f"status IN ({AGENT_STEP_STATUSES_SQL})",
            name="ck_agent_steps_status_valid",
        ),
        sa.CheckConstraint(
            "input_tokens >= 0 AND output_tokens >= 0",
            name="ck_agent_steps_tokens_nonneg",
        ),
        sa.CheckConstraint(
            "cost_micro_usd >= 0 AND latency_ms >= 0",
            name="ck_agent_steps_cost_latency_nonneg",
        ),
    )

    op.create_table(
        "agent_proposals",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("agent_run_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("invoice_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("evidence_epoch", sa.BigInteger(), nullable=False),
        sa.Column("proposal_type", sa.Text(), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("rationale", sa.Text(), nullable=False),
        sa.Column(
            "payload_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "cited_claim_ids",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "cited_policy_refs",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("guard_status", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("reviewed_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("review_note", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_agent_proposals"),
        sa.ForeignKeyConstraint(["org_id"], ["organizations.id"], name="fk_agent_proposals_org_id"),
        sa.ForeignKeyConstraint(
            ["agent_run_id"],
            ["agent_runs.id"],
            name="fk_agent_proposals_agent_run_id",
        ),
        sa.ForeignKeyConstraint(
            ["invoice_id"],
            ["invoices.id"],
            name="fk_agent_proposals_invoice_id",
        ),
        sa.ForeignKeyConstraint(
            ["reviewed_by"],
            ["users.id"],
            name="fk_agent_proposals_reviewed_by",
        ),
        sa.CheckConstraint(
            f"proposal_type IN ({AGENT_PROPOSAL_TYPES_SQL})",
            name="ck_agent_proposals_proposal_type_valid",
        ),
        sa.CheckConstraint(
            f"guard_status IN ({AGENT_GUARD_STATUSES_SQL})",
            name="ck_agent_proposals_guard_status_valid",
        ),
        sa.CheckConstraint(
            f"status IN ({AGENT_PROPOSAL_STATUSES_SQL})",
            name="ck_agent_proposals_status_valid",
        ),
        sa.CheckConstraint(
            "(status IN ('approved', 'rejected') AND reviewed_at IS NOT NULL) "
            "OR (status NOT IN ('approved', 'rejected') AND reviewed_at IS NULL)",
            name="ck_agent_proposals_review_consistent",
        ),
    )
    op.create_index("ix_agent_proposals_org_invoice", "agent_proposals", ["org_id", "invoice_id"])

    # Append-only triggers on agent_steps
    op.execute(
        """
        CREATE TRIGGER trg_agent_steps_block_mutation
        BEFORE UPDATE OR DELETE ON public.agent_steps
        FOR EACH ROW
        EXECUTE FUNCTION proofrail_block_append_only_mutation();
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_agent_steps_block_truncate
        BEFORE TRUNCATE ON public.agent_steps
        FOR EACH STATEMENT
        EXECUTE FUNCTION proofrail_block_append_only_mutation();
        """
    )

    # Least-privilege grants + ENABLE/FORCE RLS
    op.execute("GRANT SELECT, INSERT, UPDATE ON TABLE public.agent_runs TO proofrail_app")
    op.execute("GRANT SELECT, INSERT ON TABLE public.agent_steps TO proofrail_app")
    op.execute("GRANT SELECT, INSERT, UPDATE ON TABLE public.agent_proposals TO proofrail_app")

    for table in ("agent_runs", "agent_steps", "agent_proposals"):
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
    for table in ("agent_proposals", "agent_steps", "agent_runs"):
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON public.{table}")
        op.execute(f"ALTER TABLE public.{table} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE public.{table} DISABLE ROW LEVEL SECURITY")
        op.execute(f"REVOKE ALL ON TABLE public.{table} FROM proofrail_app")

    op.execute("DROP TRIGGER IF EXISTS trg_agent_steps_block_truncate ON public.agent_steps")
    op.execute("DROP TRIGGER IF EXISTS trg_agent_steps_block_mutation ON public.agent_steps")
    op.drop_index("ix_agent_proposals_org_invoice", table_name="agent_proposals")
    op.drop_table("agent_proposals")
    op.drop_table("agent_steps")
    op.drop_index("ix_agent_runs_org_invoice", table_name="agent_runs")
    op.drop_table("agent_runs")
