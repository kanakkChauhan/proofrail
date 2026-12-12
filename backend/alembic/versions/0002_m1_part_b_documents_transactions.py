"""M1 Part B: documents, emails, and transaction tables (Spec §10.3-10.4).

Revision ID: 0002_m1_part_b
Revises: 0001_m1_part_a
Create Date: 2026-12-13 00:40:00+00:00

Notes:
- Append-only tables (`extraction_runs`, `invoice_versions`, `invoice_lines`) get their
  BEFORE UPDATE OR DELETE immutability triggers in M1 Part C.
- Circular FKs (`documents.current_version_id`, `invoices.current_version_id`) are added
  here as DEFERRABLE INITIALLY DEFERRED per D-003.
- Resolves deferred FK `bank_change_requests.source_email_id -> emails(id)` from D-003.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002_m1_part_b"
down_revision: str | Sequence[str] | None = "0001_m1_part_a"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

INVOICE_STATES_SQL = (
    "'RECEIVED','SANITISING','FILE_REJECTED','EXTRACTING','EXTRACTION_REVIEW',"
    "'VALIDATING','DUPLICATE_BLOCKED','EXCEPTION','INVESTIGATING',"
    "'PENDING_VENDOR_INFO','READY_FOR_PAYMENT','AWAITING_APPROVAL','APPROVED',"
    "'PAYMENT_IN_PROGRESS','PAID_VERIFIED','ON_HOLD','ESCALATED','REJECTED','CANCELLED'"
)


def upgrade() -> None:
    # ------------------------------------------------------------------
    # §10.3 Documents and Communications
    # ------------------------------------------------------------------
    op.create_table(
        "documents",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("doc_type", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=True),
        sa.Column("vendor_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("current_version_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("created_by", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "doc_type IN ('invoice', 'po', 'grn', 'email', 'policy_source', 'other')",
            name="ck_documents_doc_type_valid",
        ),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name="fk_documents_org_id_organizations",
        ),
        sa.ForeignKeyConstraint(
            ["vendor_id"],
            ["vendors.id"],
            name="fk_documents_vendor_id_vendors",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name="fk_documents_created_by_users",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_documents"),
    )
    op.create_index("ix_documents_vendor_id", "documents", ["vendor_id"], unique=False)

    op.create_table(
        "document_versions",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("document_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("version_no", sa.Integer(), nullable=False),
        sa.Column("storage_key", sa.Text(), nullable=False),
        sa.Column("sanitized_key", sa.Text(), nullable=True),
        sa.Column("sha256", sa.LargeBinary(), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("mime", sa.Text(), nullable=False),
        sa.Column("page_count", sa.Integer(), nullable=True),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("reject_reason", sa.Text(), nullable=True),
        sa.Column("uploaded_by", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('received', 'sanitised', 'rejected', 'processed')",
            name="ck_document_versions_status_valid",
        ),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name="fk_document_versions_org_id_organizations",
        ),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["documents.id"],
            name="fk_document_versions_document_id_documents",
        ),
        sa.ForeignKeyConstraint(
            ["uploaded_by"],
            ["users.id"],
            name="fk_document_versions_uploaded_by_users",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_document_versions"),
        sa.UniqueConstraint(
            "document_id",
            "version_no",
            name="uq_document_versions_document_id_version_no",
        ),
        sa.UniqueConstraint("org_id", "sha256", name="uq_document_versions_org_id_sha256"),
    )

    op.create_foreign_key(
        "fk_documents_current_version_id_document_versions",
        "documents",
        "document_versions",
        ["current_version_id"],
        ["id"],
        deferrable=True,
        initially="DEFERRED",
    )

    op.create_table(
        "document_pages",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("document_version_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("page_no", sa.Integer(), nullable=False),
        sa.Column("image_key", sa.Text(), nullable=False),
        sa.Column("width_px", sa.Integer(), nullable=False),
        sa.Column("height_px", sa.Integer(), nullable=False),
        sa.Column("text_words", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("ocr_words", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("phash", sa.BigInteger(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name="fk_document_pages_org_id_organizations",
        ),
        sa.ForeignKeyConstraint(
            ["document_version_id"],
            ["document_versions.id"],
            name="fk_document_pages_document_version_id_document_versions",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_document_pages"),
        sa.UniqueConstraint(
            "document_version_id",
            "page_no",
            name="uq_document_pages_document_version_id_page_no",
        ),
    )
    op.create_index("ix_document_pages_phash", "document_pages", ["phash"], unique=False)

    op.create_table(
        "emails",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("message_id", sa.Text(), nullable=False),
        sa.Column("document_version_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("from_addr", sa.Text(), nullable=False),
        sa.Column("reply_to", sa.Text(), nullable=True),
        sa.Column("to_addrs", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("subject", sa.Text(), nullable=False),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("headers", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("body_text", sa.Text(), nullable=False),
        sa.Column("auth_results", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("vendor_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "trust_flags",
            postgresql.ARRAY(sa.Text()),
            server_default=sa.text("'{}'::text[]"),
            nullable=False,
        ),
        sa.Column("direction", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "direction IN ('inbound', 'outbound_draft')",
            name="ck_emails_direction_valid",
        ),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name="fk_emails_org_id_organizations",
        ),
        sa.ForeignKeyConstraint(
            ["document_version_id"],
            ["document_versions.id"],
            name="fk_emails_document_version_id_document_versions",
        ),
        sa.ForeignKeyConstraint(
            ["vendor_id"],
            ["vendors.id"],
            name="fk_emails_vendor_id_vendors",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_emails"),
        sa.UniqueConstraint("org_id", "message_id", name="uq_emails_org_id_message_id"),
    )
    op.create_index("ix_emails_vendor_id", "emails", ["vendor_id"], unique=False)

    # Resolve deferred FK from Part A (D-003)
    op.create_foreign_key(
        "fk_bank_change_requests_source_email_id_emails",
        "bank_change_requests",
        "emails",
        ["source_email_id"],
        ["id"],
    )

    op.create_table(
        "extraction_runs",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("document_version_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("schema_version", sa.Text(), nullable=False),
        sa.Column("strategy", sa.Text(), nullable=False),
        sa.Column("result", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("risk_tier", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("cost_micro_usd", sa.BigInteger(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "strategy IN ('text_layer', 'vision', 'hybrid', 'baseline_b1')",
            name="ck_extraction_runs_strategy_valid",
        ),
        sa.CheckConstraint(
            "risk_tier IN ('AUTO', 'REVIEW', 'BLOCK')",
            name="ck_extraction_runs_risk_tier_valid",
        ),
        sa.CheckConstraint(
            "status IN ('succeeded', 'failed')",
            name="ck_extraction_runs_status_valid",
        ),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name="fk_extraction_runs_org_id_organizations",
        ),
        sa.ForeignKeyConstraint(
            ["document_version_id"],
            ["document_versions.id"],
            name="fk_extraction_runs_document_version_id_document_versions",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_extraction_runs"),
    )
    op.create_index(
        "ix_extraction_runs_document_version_id_created_at",
        "extraction_runs",
        ["document_version_id", sa.text("created_at DESC")],
        unique=False,
    )

    # ------------------------------------------------------------------
    # §10.4 Transactions
    # ------------------------------------------------------------------
    op.create_table(
        "purchase_orders",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("po_number", sa.Text(), nullable=False),
        sa.Column("vendor_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("currency", sa.Text(), server_default=sa.text("'INR'"), nullable=False),
        sa.Column("total_paise", sa.BigInteger(), nullable=False),
        sa.Column("ordered_on", sa.Date(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('open', 'closed', 'cancelled')",
            name="ck_purchase_orders_status_valid",
        ),
        sa.CheckConstraint(
            "length(currency) = 3",
            name="ck_purchase_orders_currency_len_3",
        ),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name="fk_purchase_orders_org_id_organizations",
        ),
        sa.ForeignKeyConstraint(
            ["vendor_id"],
            ["vendors.id"],
            name="fk_purchase_orders_vendor_id_vendors",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_purchase_orders"),
        sa.UniqueConstraint("org_id", "po_number", name="uq_purchase_orders_org_id_po_number"),
    )
    op.create_index(
        "ix_purchase_orders_vendor_id",
        "purchase_orders",
        ["vendor_id"],
        unique=False,
    )

    op.create_table(
        "po_lines",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("po_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("line_no", sa.Integer(), nullable=False),
        sa.Column("item_code", sa.Text(), nullable=True),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("qty", sa.Numeric(precision=14, scale=3), nullable=False),
        sa.Column("unit_price_paise", sa.BigInteger(), nullable=False),
        sa.Column("tax_rate_bp", sa.Integer(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name="fk_po_lines_org_id_organizations",
        ),
        sa.ForeignKeyConstraint(
            ["po_id"],
            ["purchase_orders.id"],
            name="fk_po_lines_po_id_purchase_orders",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_po_lines"),
        sa.UniqueConstraint("po_id", "line_no", name="uq_po_lines_po_id_line_no"),
    )

    op.create_table(
        "goods_receipts",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("grn_number", sa.Text(), nullable=False),
        sa.Column("po_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("received_on", sa.Date(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name="fk_goods_receipts_org_id_organizations",
        ),
        sa.ForeignKeyConstraint(
            ["po_id"],
            ["purchase_orders.id"],
            name="fk_goods_receipts_po_id_purchase_orders",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_goods_receipts"),
        sa.UniqueConstraint(
            "org_id",
            "grn_number",
            name="uq_goods_receipts_org_id_grn_number",
        ),
    )

    op.create_table(
        "grn_lines",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("grn_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("po_line_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("qty_received", sa.Numeric(precision=14, scale=3), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name="fk_grn_lines_org_id_organizations",
        ),
        sa.ForeignKeyConstraint(
            ["grn_id"],
            ["goods_receipts.id"],
            name="fk_grn_lines_grn_id_goods_receipts",
        ),
        sa.ForeignKeyConstraint(
            ["po_line_id"],
            ["po_lines.id"],
            name="fk_grn_lines_po_line_id_po_lines",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_grn_lines"),
        sa.UniqueConstraint("grn_id", "po_line_id", name="uq_grn_lines_grn_id_po_line_id"),
    )

    op.create_table(
        "invoices",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("vendor_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("invoice_number_norm", sa.Text(), nullable=False),
        sa.Column("fiscal_year", sa.Text(), nullable=False),
        sa.Column("po_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("current_version_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("source_document_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("row_version", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("evidence_epoch", sa.BigInteger(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            f"status IN ({INVOICE_STATES_SQL})",
            name="ck_invoices_status_valid",
        ),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name="fk_invoices_org_id_organizations",
        ),
        sa.ForeignKeyConstraint(
            ["vendor_id"],
            ["vendors.id"],
            name="fk_invoices_vendor_id_vendors",
        ),
        sa.ForeignKeyConstraint(
            ["po_id"],
            ["purchase_orders.id"],
            name="fk_invoices_po_id_purchase_orders",
        ),
        sa.ForeignKeyConstraint(
            ["source_document_id"],
            ["documents.id"],
            name="fk_invoices_source_document_id_documents",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_invoices"),
    )
    op.create_index(
        "uq_invoices_active_number",
        "invoices",
        ["org_id", "vendor_id", "invoice_number_norm", "fiscal_year"],
        unique=True,
        postgresql_where=sa.text("status <> 'CANCELLED'"),
    )
    op.create_index("ix_invoices_status", "invoices", ["status"], unique=False)
    op.create_index("ix_invoices_vendor_id", "invoices", ["vendor_id"], unique=False)

    op.create_table(
        "invoice_versions",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("invoice_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("version_no", sa.Integer(), nullable=False),
        sa.Column("invoice_date", sa.Date(), nullable=True),
        sa.Column("due_date", sa.Date(), nullable=True),
        sa.Column("currency", sa.Text(), server_default=sa.text("'INR'"), nullable=False),
        sa.Column("taxable_paise", sa.BigInteger(), nullable=False),
        sa.Column("cgst_paise", sa.BigInteger(), nullable=False),
        sa.Column("sgst_paise", sa.BigInteger(), nullable=False),
        sa.Column("igst_paise", sa.BigInteger(), nullable=False),
        sa.Column("grand_total_paise", sa.BigInteger(), nullable=False),
        sa.Column("payee_account_hmac", sa.LargeBinary(), nullable=True),
        sa.Column("payee_ifsc", postgresql.CHAR(length=11), nullable=True),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("extraction_run_id", postgresql.UUID(as_uuid=True), nullable=True),
        # Nullable per D-005 (automated extraction has no human user).
        sa.Column("created_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "length(currency) = 3",
            name="ck_invoice_versions_currency_len_3",
        ),
        sa.CheckConstraint(
            "reason IN ('extraction', 'human_correction')",
            name="ck_invoice_versions_reason_valid",
        ),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name="fk_invoice_versions_org_id_organizations",
        ),
        sa.ForeignKeyConstraint(
            ["invoice_id"],
            ["invoices.id"],
            name="fk_invoice_versions_invoice_id_invoices",
        ),
        sa.ForeignKeyConstraint(
            ["extraction_run_id"],
            ["extraction_runs.id"],
            name="fk_invoice_versions_extraction_run_id_extraction_runs",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name="fk_invoice_versions_created_by_users",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_invoice_versions"),
        sa.UniqueConstraint(
            "invoice_id",
            "version_no",
            name="uq_invoice_versions_invoice_id_version_no",
        ),
    )

    op.create_foreign_key(
        "fk_invoices_current_version_id_invoice_versions",
        "invoices",
        "invoice_versions",
        ["current_version_id"],
        ["id"],
        deferrable=True,
        initially="DEFERRED",
    )

    op.create_table(
        "invoice_lines",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("invoice_version_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("line_no", sa.Integer(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("hsn_sac", sa.Text(), nullable=True),
        sa.Column("qty", sa.Numeric(precision=14, scale=3), nullable=False),
        sa.Column("unit_price_paise", sa.BigInteger(), nullable=False),
        sa.Column("taxable_paise", sa.BigInteger(), nullable=False),
        sa.Column("tax_rate_bp", sa.Integer(), nullable=False),
        sa.Column("po_line_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("mapping_status", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "mapping_status IN ('none', 'proposed', 'confirmed')",
            name="ck_invoice_lines_mapping_status_valid",
        ),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name="fk_invoice_lines_org_id_organizations",
        ),
        sa.ForeignKeyConstraint(
            ["invoice_version_id"],
            ["invoice_versions.id"],
            name="fk_invoice_lines_invoice_version_id_invoice_versions",
        ),
        sa.ForeignKeyConstraint(
            ["po_line_id"],
            ["po_lines.id"],
            name="fk_invoice_lines_po_line_id_po_lines",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_invoice_lines"),
        sa.UniqueConstraint(
            "invoice_version_id",
            "line_no",
            name="uq_invoice_lines_invoice_version_id_line_no",
        ),
    )


def downgrade() -> None:
    op.drop_constraint(
        "fk_bank_change_requests_source_email_id_emails",
        "bank_change_requests",
        type_="foreignkey",
    )
    op.drop_constraint(
        "fk_invoices_current_version_id_invoice_versions",
        "invoices",
        type_="foreignkey",
    )
    op.drop_constraint(
        "fk_documents_current_version_id_document_versions",
        "documents",
        type_="foreignkey",
    )

    op.drop_table("invoice_lines")
    op.drop_table("invoice_versions")

    op.drop_index("ix_invoices_vendor_id", table_name="invoices")
    op.drop_index("ix_invoices_status", table_name="invoices")
    op.drop_index("uq_invoices_active_number", table_name="invoices")
    op.drop_table("invoices")

    op.drop_table("grn_lines")
    op.drop_table("goods_receipts")
    op.drop_table("po_lines")

    op.drop_index("ix_purchase_orders_vendor_id", table_name="purchase_orders")
    op.drop_table("purchase_orders")

    op.drop_index(
        "ix_extraction_runs_document_version_id_created_at",
        table_name="extraction_runs",
    )
    op.drop_table("extraction_runs")

    op.drop_index("ix_emails_vendor_id", table_name="emails")
    op.drop_table("emails")

    op.drop_index("ix_document_pages_phash", table_name="document_pages")
    op.drop_table("document_pages")

    op.drop_table("document_versions")

    op.drop_index("ix_documents_vendor_id", table_name="documents")
    op.drop_table("documents")
