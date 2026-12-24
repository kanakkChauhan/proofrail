"""ORM model for M11 append-only tamper-evident AP evidence packs."""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    LargeBinary,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class EvidencePack(Base):
    """Immutable SHA-256-sealed provenance bundle for an invoice at one epoch."""

    __tablename__ = "evidence_packs"
    __table_args__ = (
        CheckConstraint("octet_length(pack_sha256) = 32", name="sha256_len"),
        CheckConstraint("audit_chain_valid = true", name="audit_valid"),
        Index("evidence_packs_org_invoice_idx", "org_id", "invoice_id", "created_at"),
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
    pack_version: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'v1'"))
    pack_sha256: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    pack_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    audit_chain_valid: Mapped[bool] = mapped_column(Boolean, nullable=False)
    created_by: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id"),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
