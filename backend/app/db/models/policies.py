"""Approval policy documents and append-only policy chunks ORM models (M5, D-018)."""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base

POLICY_STATUSES_SQL = "'active', 'superseded', 'archived'"


class PolicyDocument(Base):
    """Versioned tenant policy document containing text and structured approval limits."""

    __tablename__ = "policy_documents"
    __table_args__ = (
        UniqueConstraint("org_id", "code", "version_no", name="uq_policy_documents_org_code_ver"),
        CheckConstraint("version_no >= 1", name="version_no_positive"),
        CheckConstraint(f"status IN ({POLICY_STATUSES_SQL})", name="status_valid"),
        CheckConstraint("octet_length(content_sha256) = 32", name="sha256_len_32"),
        Index(
            "ix_policy_documents_one_active",
            "org_id",
            "code",
            unique=True,
            postgresql_where=text("status = 'active'"),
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
    code: Mapped[str] = mapped_column(Text, nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    version_no: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    effective_from: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    effective_to: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    content_sha256: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    body_text: Mapped[str] = mapped_column(Text, nullable=False)
    rules_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        server_default=text("'{}'::jsonb"),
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


class PolicyChunk(Base):
    """Append-only policy section chunk indexed with Postgres FTS and pg_trgm."""

    __tablename__ = "policy_chunks"
    __table_args__ = (
        UniqueConstraint("policy_document_id", "chunk_no", name="uq_policy_chunks_doc_chunk_no"),
        CheckConstraint("chunk_no >= 1", name="chunk_no_positive"),
        CheckConstraint("char_start >= 0 AND char_end > char_start", name="char_range"),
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
    policy_document_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("policy_documents.id"),
        nullable=False,
    )
    chunk_no: Mapped[int] = mapped_column(Integer, nullable=False)
    section_heading: Mapped[str] = mapped_column(Text, nullable=False)
    citation_ref: Mapped[str] = mapped_column(Text, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    char_start: Mapped[int] = mapped_column(Integer, nullable=False)
    char_end: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
