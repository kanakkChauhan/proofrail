"""Purchase order, goods receipt, and invoice ORM models (Spec §10.4)."""

from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    Numeric,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import CHAR
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base

INVOICE_STATES_SQL = (
    "'RECEIVED','SANITISING','FILE_REJECTED','EXTRACTING','EXTRACTION_REVIEW',"
    "'VALIDATING','DUPLICATE_BLOCKED','EXCEPTION','INVESTIGATING',"
    "'PENDING_VENDOR_INFO','READY_FOR_PAYMENT','AWAITING_APPROVAL','APPROVED',"
    "'PAYMENT_IN_PROGRESS','PAID_VERIFIED','ON_HOLD','ESCALATED','REJECTED','CANCELLED'"
)


class PurchaseOrder(Base):
    """Purchase order header."""

    __tablename__ = "purchase_orders"
    __table_args__ = (
        UniqueConstraint("org_id", "po_number"),
        CheckConstraint("status IN ('open', 'closed', 'cancelled')", name="status_valid"),
        CheckConstraint("length(currency) = 3", name="currency_len_3"),
        Index("ix_purchase_orders_vendor_id", "vendor_id"),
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
    po_number: Mapped[str] = mapped_column(Text, nullable=False)
    vendor_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("vendors.id"),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(Text, nullable=False)
    currency: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        server_default=text("'INR'"),
    )
    total_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    ordered_on: Mapped[date] = mapped_column(Date, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )


class POLine(Base):
    """Line item belonging to a purchase order."""

    __tablename__ = "po_lines"
    __table_args__ = (UniqueConstraint("po_id", "line_no"),)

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
    po_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("purchase_orders.id"),
        nullable=False,
    )
    line_no: Mapped[int] = mapped_column(Integer, nullable=False)
    item_code: Mapped[str | None] = mapped_column(Text, nullable=True)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    qty: Mapped[Decimal] = mapped_column(Numeric(14, 3), nullable=False)
    unit_price_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    tax_rate_bp: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )


class GoodsReceipt(Base):
    """Goods receipt note (GRN) header."""

    __tablename__ = "goods_receipts"
    __table_args__ = (UniqueConstraint("org_id", "grn_number"),)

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
    grn_number: Mapped[str] = mapped_column(Text, nullable=False)
    po_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("purchase_orders.id"),
        nullable=False,
    )
    received_on: Mapped[date] = mapped_column(Date, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )


class GRNLine(Base):
    """Received quantity line on a goods receipt note."""

    __tablename__ = "grn_lines"
    __table_args__ = (UniqueConstraint("grn_id", "po_line_id"),)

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
    grn_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("goods_receipts.id"),
        nullable=False,
    )
    po_line_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("po_lines.id"),
        nullable=False,
    )
    qty_received: Mapped[Decimal] = mapped_column(Numeric(14, 3), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )


class Invoice(Base):
    """Invoice workflow aggregate (Spec §10.4, §12.2)."""

    __tablename__ = "invoices"
    __table_args__ = (
        CheckConstraint(f"status IN ({INVOICE_STATES_SQL})", name="status_valid"),
        Index(
            "uq_invoices_active_number",
            "org_id",
            "vendor_id",
            "invoice_number_norm",
            "fiscal_year",
            unique=True,
            postgresql_where=text("status <> 'CANCELLED'"),
        ),
        Index("ix_invoices_status", "status"),
        Index("ix_invoices_vendor_id", "vendor_id"),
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
    vendor_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("vendors.id"),
        nullable=True,
    )
    invoice_number_norm: Mapped[str] = mapped_column(Text, nullable=False)
    fiscal_year: Mapped[str] = mapped_column(Text, nullable=False)
    po_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("purchase_orders.id"),
        nullable=True,
    )
    status: Mapped[str] = mapped_column(Text, nullable=False)
    current_version_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey(
            "invoice_versions.id",
            use_alter=True,
            deferrable=True,
            initially="DEFERRED",
            name="fk_invoices_current_version_id_invoice_versions",
        ),
        nullable=True,
    )
    source_document_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("documents.id"),
        nullable=False,
    )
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


class InvoiceVersion(Base):
    """Immutable invoice snapshot [append-only; triggers in M1 Part C]."""

    __tablename__ = "invoice_versions"
    __table_args__ = (
        UniqueConstraint("invoice_id", "version_no"),
        CheckConstraint("length(currency) = 3", name="currency_len_3"),
        CheckConstraint("reason IN ('extraction', 'human_correction')", name="reason_valid"),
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
    version_no: Mapped[int] = mapped_column(Integer, nullable=False)
    invoice_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    due_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    currency: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        server_default=text("'INR'"),
    )
    taxable_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    cgst_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    sgst_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    igst_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    grand_total_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    payee_account_hmac: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    payee_ifsc: Mapped[str | None] = mapped_column(CHAR(11), nullable=True)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    extraction_run_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("extraction_runs.id"),
        nullable=True,
    )
    # Nullable per D-005 (automated extraction has no human user).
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


class InvoiceLine(Base):
    """Line item for an invoice snapshot [append-only; triggers in M1 Part C]."""

    __tablename__ = "invoice_lines"
    __table_args__ = (
        UniqueConstraint("invoice_version_id", "line_no"),
        CheckConstraint(
            "mapping_status IN ('none', 'proposed', 'confirmed')",
            name="mapping_status_valid",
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
    invoice_version_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("invoice_versions.id"),
        nullable=False,
    )
    line_no: Mapped[int] = mapped_column(Integer, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    hsn_sac: Mapped[str | None] = mapped_column(Text, nullable=True)
    qty: Mapped[Decimal] = mapped_column(Numeric(14, 3), nullable=False)
    unit_price_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    taxable_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    tax_rate_bp: Mapped[int] = mapped_column(Integer, nullable=False)
    po_line_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("po_lines.id"),
        nullable=True,
    )
    mapping_status: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
