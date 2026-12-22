"""Append-only versioned facts ledger ORM model (M6 reconciliation of D-003/D-014)."""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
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

FACT_ENTITY_TYPES_SQL = "'vendor', 'vendor_bank_account', 'vendor_contact', 'invoice', 'policy'"
FACT_STATUSES_SQL = "'proposed', 'verified', 'superseded', 'revoked'"


class FactVersion(Base):
    """Append-only versioned fact backed by evidence or onboarding/seed provenance."""

    __tablename__ = "fact_versions"
    __table_args__ = (
        UniqueConstraint(
            "org_id",
            "entity_type",
            "entity_id",
            "fact_key",
            "version_no",
            name="uq_fact_versions_entity_key_version",
        ),
        CheckConstraint(f"entity_type IN ({FACT_ENTITY_TYPES_SQL})", name="entity_type_valid"),
        CheckConstraint("version_no >= 1", name="version_no_positive"),
        CheckConstraint(f"status IN ({FACT_STATUSES_SQL})", name="status_valid"),
        Index("ix_fact_versions_entity", "org_id", "entity_type", "entity_id", "fact_key"),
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
    entity_type: Mapped[str] = mapped_column(Text, nullable=False)
    entity_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    fact_key: Mapped[str] = mapped_column(Text, nullable=False)
    version_no: Mapped[int] = mapped_column(Integer, nullable=False)
    value_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    # DB-level FK -> evidence(id) enforced by migration 0006 (evidence has no ORM model).
    evidence_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        nullable=True,
    )
    supersedes_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("fact_versions.id"),
        nullable=True,
    )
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
