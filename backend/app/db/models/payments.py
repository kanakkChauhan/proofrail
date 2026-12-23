"""ORM models for M9 payment instructions and append-only status history."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    LargeBinary,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import CHAR
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base

PAYMENT_STATUSES_SQL = "'CREATED', 'SENT', 'CONFIRMED', 'FAILED', 'RECONCILED'"


class PaymentInstruction(Base):
    """Idempotent payment instruction tied to an approved invoice and verified bank fact."""

    __tablename__ = "payment_instructions"
    __table_args__ = (
        UniqueConstraint(
            "org_id", "idempotency_key", name="uq_payment_instructions_org_idempotency"
        ),
        CheckConstraint("amount_paise > 0", name="amount_positive"),
        CheckConstraint(f"status IN ({PAYMENT_STATUSES_SQL})", name="status_valid"),
        Index("ix_payment_instructions_org_invoice", "org_id", "invoice_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    org_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("organizations.id"), nullable=False
    )
    invoice_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("invoices.id"), nullable=False
    )
    amount_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[str] = mapped_column(CHAR(3), nullable=False, server_default=text("'INR'"))
    payee_account_hmac: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    ifsc: Mapped[str] = mapped_column(CHAR(11), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(Text, nullable=False)
    payload_sha256: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'CREATED'"))
    evidence_epoch: Mapped[int] = mapped_column(BigInteger, nullable=False)
    approval_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("approvals.id"), nullable=False
    )
    fact_version_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("fact_versions.id"), nullable=False
    )
    erp_reference: Mapped[str | None] = mapped_column(Text, nullable=True)
    failure_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("users.id"), nullable=False
    )
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class PaymentStatusHistory(Base):
    """Append-only state transition ledger for payment instructions."""

    __tablename__ = "payment_status_history"
    __table_args__ = (
        CheckConstraint(f"to_status IN ({PAYMENT_STATUSES_SQL})", name="to_valid"),
        Index("ix_payment_status_history_org_payment", "org_id", "payment_instruction_id"),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    org_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("organizations.id"), nullable=False
    )
    payment_instruction_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("payment_instructions.id"), nullable=False
    )
    from_status: Mapped[str | None] = mapped_column(Text, nullable=True)
    to_status: Mapped[str] = mapped_column(Text, nullable=False)
    actor_ref: Mapped[str] = mapped_column(Text, nullable=False)
    erp_reference: Mapped[str | None] = mapped_column(Text, nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
