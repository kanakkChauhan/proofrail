"""Agent run, append-only step trace, and proposal ORM models (M7, D-019)."""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base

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


class AgentRun(Base):
    """One bounded, read/propose-only agent investigation run for an invoice."""

    __tablename__ = "agent_runs"
    __table_args__ = (
        CheckConstraint(f"status IN ({AGENT_RUN_STATUSES_SQL})", name="status_valid"),
        CheckConstraint("step_count >= 0", name="step_count_nonneg"),
        CheckConstraint("max_steps >= 1 AND max_steps <= 20", name="max_steps_range"),
        CheckConstraint("input_tokens >= 0 AND output_tokens >= 0", name="tokens_nonneg"),
        CheckConstraint("cost_micro_usd >= 0 AND budget_cap_micro_usd >= 0", name="cost_nonneg"),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    org_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("organizations.id"),
        nullable=False,
    )
    invoice_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("invoices.id"),
        nullable=False,
    )
    evidence_epoch: Mapped[int] = mapped_column(BigInteger, nullable=False)
    model_id: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    step_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    max_steps: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("6"))
    input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    cost_micro_usd: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        server_default=text("0"),
    )
    budget_cap_micro_usd: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        server_default=text("0"),
    )
    error_code: Mapped[str | None] = mapped_column(Text, nullable=True)
    final_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id"),
        nullable=True,
    )
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )


class AgentStep(Base):
    """Append-only immutable trace of every model decision, tool call, or refusal."""

    __tablename__ = "agent_steps"
    __table_args__ = (
        UniqueConstraint("agent_run_id", "step_no", name="uq_agent_steps_run_step_no"),
        CheckConstraint("step_no >= 1", name="step_no_positive"),
        CheckConstraint(f"step_type IN ({AGENT_STEP_TYPES_SQL})", name="step_type_valid"),
        CheckConstraint(f"status IN ({AGENT_STEP_STATUSES_SQL})", name="status_valid"),
        CheckConstraint("input_tokens >= 0 AND output_tokens >= 0", name="tokens_nonneg"),
        CheckConstraint("cost_micro_usd >= 0 AND latency_ms >= 0", name="cost_latency_nonneg"),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    org_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("organizations.id"),
        nullable=False,
    )
    agent_run_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("agent_runs.id"),
        nullable=False,
    )
    step_no: Mapped[int] = mapped_column(Integer, nullable=False)
    step_type: Mapped[str] = mapped_column(Text, nullable=False)
    tool_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    args_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        server_default=text("'{}'::jsonb"),
    )
    output_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        server_default=text("'{}'::jsonb"),
    )
    status: Mapped[str] = mapped_column(Text, nullable=False)
    error_code: Mapped[str | None] = mapped_column(Text, nullable=True)
    input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    cost_micro_usd: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        server_default=text("0"),
    )
    latency_ms: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )


class AgentProposal(Base):
    """Non-executing recommendation proposed by an agent run and reviewed by a human."""

    __tablename__ = "agent_proposals"
    __table_args__ = (
        CheckConstraint(
            f"proposal_type IN ({AGENT_PROPOSAL_TYPES_SQL})",
            name="proposal_type_valid",
        ),
        CheckConstraint(
            f"guard_status IN ({AGENT_GUARD_STATUSES_SQL})",
            name="guard_status_valid",
        ),
        CheckConstraint(f"status IN ({AGENT_PROPOSAL_STATUSES_SQL})", name="status_valid"),
        CheckConstraint(
            "(status IN ('approved', 'rejected') AND reviewed_at IS NOT NULL) "
            "OR (status NOT IN ('approved', 'rejected') AND reviewed_at IS NULL)",
            name="review_consistent",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    org_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("organizations.id"),
        nullable=False,
    )
    agent_run_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("agent_runs.id"),
        nullable=False,
    )
    invoice_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("invoices.id"),
        nullable=False,
    )
    evidence_epoch: Mapped[int] = mapped_column(BigInteger, nullable=False)
    proposal_type: Mapped[str] = mapped_column(Text, nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    rationale: Mapped[str] = mapped_column(Text, nullable=False)
    payload_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        server_default=text("'{}'::jsonb"),
    )
    cited_claim_ids: Mapped[list[str]] = mapped_column(
        JSONB,
        nullable=False,
        server_default=text("'[]'::jsonb"),
    )
    cited_policy_refs: Mapped[list[str]] = mapped_column(
        JSONB,
        nullable=False,
        server_default=text("'[]'::jsonb"),
    )
    guard_status: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    reviewed_by: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id"),
        nullable=True,
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    review_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
