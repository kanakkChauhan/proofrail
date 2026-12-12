"""Vendor master, contacts, trusted bank accounts, and bank-change requests (Spec §10.2)."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    Boolean,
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
from sqlalchemy.dialects.postgresql import (
    CHAR,
    TSTZRANGE,
    ExcludeConstraint,
    Range,
)
from sqlalchemy.dialects.postgresql import (
    UUID as PG_UUID,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base

BANK_CHANGE_STATES_SQL = (
    "'SUBMITTED','PRECHECK','REJECTED_PRECHECK','PRECHECK_OK','VERIFYING',"
    "'VERIFIED_CALLBACK','VERIFICATION_FAILED','FRAUD_REVIEW','AWAITING_APPROVAL',"
    "'APPLIED','REJECTED','COOLING_OFF','EXPIRED','CANCELLED'"
)


class Vendor(Base):
    """Vendor master header."""

    __tablename__ = "vendors"
    __table_args__ = (
        UniqueConstraint("org_id", "code"),
        CheckConstraint("status IN ('active', 'on_hold', 'blocked')", name="status_valid"),
        Index(
            "uq_vendors_org_id_gstin_not_null",
            "org_id",
            "gstin",
            unique=True,
            postgresql_where=text("gstin IS NOT NULL"),
        ),
        Index(
            "ix_vendors_legal_name_trgm",
            "legal_name",
            postgresql_using="gin",
            postgresql_ops={"legal_name": "gin_trgm_ops"},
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
    legal_name: Mapped[str] = mapped_column(Text, nullable=False)
    trade_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    gstin: Mapped[str | None] = mapped_column(Text, nullable=True)
    pan: Mapped[str | None] = mapped_column(Text, nullable=True)
    state_code: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    row_version: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=text("0"),
    )
    evidence_epoch: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        server_default=text("0"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )


class VendorContact(Base):
    """Pre-registered vendor contact points used for verified callbacks."""

    __tablename__ = "vendor_contacts"
    __table_args__ = (
        UniqueConstraint("vendor_id", "kind", "value"),
        CheckConstraint("kind IN ('phone', 'email')", name="kind_valid"),
        CheckConstraint(
            "registered_via IN ('onboarding', 'verified_change', 'seed')",
            name="registered_via_valid",
        ),
        CheckConstraint("status IN ('active', 'frozen', 'superseded')", name="status_valid"),
        Index(
            "ix_vendor_contacts_vendor_kind_active",
            "vendor_id",
            "kind",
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
    vendor_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("vendors.id"),
        nullable=False,
    )
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    value: Mapped[str] = mapped_column(Text, nullable=False)
    label: Mapped[str | None] = mapped_column(Text, nullable=True)
    registered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    registered_via: Mapped[str] = mapped_column(Text, nullable=False)
    registered_by: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id"),
        nullable=True,
    )
    status: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )


class VendorBankAccount(Base):
    """Trusted vendor bank accounts (encrypted at rest + HMAC lookup)."""

    __tablename__ = "vendor_bank_accounts"
    __table_args__ = (
        CheckConstraint(
            "status IN ('active', 'superseded', 'revoked')",
            name="status_valid",
        ),
        ExcludeConstraint(
            ("vendor_id", "="),
            ("valid_during", "&&"),
            where=text("is_primary"),
            name="excl_vendor_bank_accounts_primary_valid_during",
            using="gist",
        ),
        Index("ix_vendor_bank_accounts_vendor_id_account_hmac", "vendor_id", "account_hmac"),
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
    vendor_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("vendors.id"),
        nullable=False,
    )
    account_enc: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    account_hmac: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    account_last4: Mapped[str] = mapped_column(CHAR(4), nullable=False)
    ifsc: Mapped[str] = mapped_column(CHAR(11), nullable=False)
    bank_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    valid_during: Mapped[Range[datetime]] = mapped_column(TSTZRANGE, nullable=False)
    is_primary: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default=text("false"),
    )
    # DEFERRED FK (D-003): -> fact_versions(id), added in M4.
    fact_version_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )


class VendorVerificationSecret(Base):
    """Out-of-band PIN hash for server-side DTMF verification challenges."""

    __tablename__ = "vendor_verification_secrets"
    __table_args__ = (
        CheckConstraint(
            "status IN ('active', 'rotated', 'revoked')",
            name="status_valid",
        ),
        CheckConstraint("failed_attempts >= 0", name="failed_attempts_non_negative"),
        Index(
            "uq_vendor_verification_secrets_vendor_active",
            "vendor_id",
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
    vendor_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("vendors.id"),
        nullable=False,
    )
    secret_hash: Mapped[str] = mapped_column(Text, nullable=False)
    issued_via: Mapped[str] = mapped_column(Text, nullable=False)
    issued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    rotated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    failed_attempts: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=text("0"),
    )
    locked_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    status: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )


class BankChangeRequest(Base):
    """Bank-detail change workflow aggregate (Spec §10.2, §12.3)."""

    __tablename__ = "bank_change_requests"
    __table_args__ = (
        CheckConstraint(f"state IN ({BANK_CHANGE_STATES_SQL})", name="state_valid"),
        Index(
            "uq_bank_change_requests_vendor_open",
            "vendor_id",
            unique=True,
            postgresql_where=text("state NOT IN ('APPLIED','REJECTED','CANCELLED','EXPIRED')"),
        ),
        Index("ix_bank_change_requests_vendor_id_state", "vendor_id", "state"),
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
    vendor_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("vendors.id"),
        nullable=False,
    )
    requested_account_enc: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    requested_account_hmac: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    requested_last4: Mapped[str] = mapped_column(CHAR(4), nullable=False)
    requested_ifsc: Mapped[str] = mapped_column(CHAR(11), nullable=False)
    # FK wired in M1 Part B (0002_m1_part_b).
    source_email_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("emails.id"),
        nullable=True,
    )
    # DEFERRED FK (D-003): -> fact_versions(id), added in M4.
    claim_fact_version_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    state: Mapped[str] = mapped_column(Text, nullable=False)
    # DEFERRED FK (D-003): -> verification_sessions(id), added in M10/M14.
    verification_session_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        nullable=True,
    )
    # DEFERRED FK (D-003): -> approvals(id), added in M8.
    approval_id: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    applied_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    row_version: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=text("0"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
