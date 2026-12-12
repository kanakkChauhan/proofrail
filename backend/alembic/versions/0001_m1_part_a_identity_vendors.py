"""M1 Part A: identity, tenancy, and vendor tables (Spec §10.1-10.2).

Revision ID: 0001_m1_part_a
Revises:
Create Date: 2026-12-12 17:45:00+00:00

Deferred foreign keys tracked per D-003 (columns exist now; FKs added later):
- bank_change_requests.source_email_id -> emails(id) [add in M1 Part B]
- vendor_bank_accounts.fact_version_id -> fact_versions(id) [add in M4]
- bank_change_requests.claim_fact_version_id -> fact_versions(id) [add in M4]
- bank_change_requests.approval_id -> approvals(id) [add in M8]
- bank_change_requests.verification_session_id -> verification_sessions(id) [add in M10/M14]
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001_m1_part_a"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

BANK_CHANGE_STATES_SQL = (
    "'SUBMITTED','PRECHECK','REJECTED_PRECHECK','PRECHECK_OK','VERIFYING',"
    "'VERIFIED_CALLBACK','VERIFICATION_FAILED','FRAUD_REVIEW','AWAITING_APPROVAL',"
    "'APPLIED','REJECTED','COOLING_OFF','EXPIRED','CANCELLED'"
)

SEEDED_ROLES: tuple[tuple[str, str], ...] = (
    ("clerk", "Accounts-payable clerk"),
    ("approver", "Payment and change approver"),
    ("controller", "Finance controller"),
    ("vendor_admin", "Vendor master administrator"),
    ("auditor", "Read-only audit reviewer"),
    ("org_admin", "Organization administrator"),
    ("agent", "Automated workflow agent principal"),
    ("voice_worker", "Voice verification worker principal"),
)


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS pgcrypto")
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    op.execute("CREATE EXTENSION IF NOT EXISTS btree_gist")
    op.execute("CREATE EXTENSION IF NOT EXISTS citext")

    # ------------------------------------------------------------------
    # §10.1 Identity and Tenancy
    # ------------------------------------------------------------------
    op.create_table(
        "organizations",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("slug", sa.Text(), nullable=False),
        sa.Column(
            "settings",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("demo_mode", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_organizations"),
        sa.UniqueConstraint("slug", name="uq_organizations_slug"),
    )

    op.create_table(
        "roles",
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("key", name="pk_roles"),
    )

    op.create_table(
        "permissions",
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("key", name="pk_permissions"),
    )

    op.create_table(
        "role_permissions",
        sa.Column("role_key", sa.Text(), nullable=False),
        sa.Column("permission_key", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(
            ["role_key"],
            ["roles.key"],
            name="fk_role_permissions_role_key_roles",
        ),
        sa.ForeignKeyConstraint(
            ["permission_key"],
            ["permissions.key"],
            name="fk_role_permissions_permission_key_permissions",
        ),
        sa.PrimaryKeyConstraint("role_key", "permission_key", name="pk_role_permissions"),
    )

    op.create_table(
        "users",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("email", sa.Text(), nullable=False),
        sa.Column("display_name", sa.Text(), nullable=False),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("totp_secret_enc", sa.LargeBinary(), nullable=True),
        sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("status IN ('active', 'disabled')", name="ck_users_status_valid"),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name="fk_users_org_id_organizations",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_users"),
        sa.UniqueConstraint("org_id", "email", name="uq_users_org_id_email"),
    )
    op.execute("ALTER TABLE users ALTER COLUMN email TYPE citext USING email::citext")

    op.create_table(
        "user_roles",
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("role_key", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name="fk_user_roles_org_id_organizations",
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_user_roles_user_id_users"),
        sa.ForeignKeyConstraint(["role_key"], ["roles.key"], name="fk_user_roles_role_key_roles"),
        sa.PrimaryKeyConstraint("user_id", "role_key", name="pk_user_roles"),
    )

    op.create_table(
        "approval_limits",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("limit_paise", sa.BigInteger(), nullable=False),
        sa.Column("valid_during", postgresql.TSTZRANGE(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("limit_paise >= 0", name="ck_approval_limits_limit_paise_non_negative"),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name="fk_approval_limits_org_id_organizations",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_approval_limits_user_id_users",
        ),
        postgresql.ExcludeConstraint(
            ("user_id", "="),
            ("valid_during", "&&"),
            name="excl_approval_limits_user_valid_during",
            using="gist",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_approval_limits"),
    )

    op.create_table(
        "sessions",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("token_hash", sa.LargeBinary(), nullable=False),
        sa.Column("csrf_hash", sa.LargeBinary(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ip", postgresql.INET(), nullable=True),
        sa.Column("user_agent", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name="fk_sessions_org_id_organizations",
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_sessions_user_id_users"),
        sa.PrimaryKeyConstraint("id", name="pk_sessions"),
        sa.UniqueConstraint("token_hash", name="uq_sessions_token_hash"),
    )
    op.create_index("ix_sessions_user_id", "sessions", ["user_id"], unique=False)
    op.create_index("ix_sessions_expires_at", "sessions", ["expires_at"], unique=False)

    op.create_table(
        "service_principals",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("key_hash", sa.LargeBinary(), nullable=False),
        sa.Column("role_key", sa.Text(), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "kind IN ('agent', 'voice_worker', 'erp_client')",
            name="ck_service_principals_kind_valid",
        ),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name="fk_service_principals_org_id_organizations",
        ),
        sa.ForeignKeyConstraint(
            ["role_key"],
            ["roles.key"],
            name="fk_service_principals_role_key_roles",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_service_principals"),
        sa.UniqueConstraint("org_id", "name", name="uq_service_principals_org_id_name"),
    )

    # Seed the 8 static roles (per §10.1 and D-003; permissions not seeded yet)
    roles_table = sa.table(
        "roles",
        sa.column("key", sa.Text()),
        sa.column("description", sa.Text()),
    )
    op.bulk_insert(
        roles_table,
        [{"key": key, "description": desc} for key, desc in SEEDED_ROLES],
    )

    # ------------------------------------------------------------------
    # §10.2 Vendors
    # ------------------------------------------------------------------
    op.create_table(
        "vendors",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("code", sa.Text(), nullable=False),
        sa.Column("legal_name", sa.Text(), nullable=False),
        sa.Column("trade_name", sa.Text(), nullable=True),
        sa.Column("gstin", sa.Text(), nullable=True),
        sa.Column("pan", sa.Text(), nullable=True),
        sa.Column("state_code", sa.Text(), nullable=True),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("row_version", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("evidence_epoch", sa.BigInteger(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('active', 'on_hold', 'blocked')",
            name="ck_vendors_status_valid",
        ),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name="fk_vendors_org_id_organizations",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_vendors"),
        sa.UniqueConstraint("org_id", "code", name="uq_vendors_org_id_code"),
    )
    op.create_index(
        "uq_vendors_org_id_gstin_not_null",
        "vendors",
        ["org_id", "gstin"],
        unique=True,
        postgresql_where=sa.text("gstin IS NOT NULL"),
    )
    op.create_index(
        "ix_vendors_legal_name_trgm",
        "vendors",
        ["legal_name"],
        unique=False,
        postgresql_using="gin",
        postgresql_ops={"legal_name": "gin_trgm_ops"},
    )

    op.create_table(
        "vendor_contacts",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("vendor_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("value", sa.Text(), nullable=False),
        sa.Column("label", sa.Text(), nullable=True),
        sa.Column("registered_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("registered_via", sa.Text(), nullable=False),
        sa.Column("registered_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("kind IN ('phone', 'email')", name="ck_vendor_contacts_kind_valid"),
        sa.CheckConstraint(
            "registered_via IN ('onboarding', 'verified_change', 'seed')",
            name="ck_vendor_contacts_registered_via_valid",
        ),
        sa.CheckConstraint(
            "status IN ('active', 'frozen', 'superseded')",
            name="ck_vendor_contacts_status_valid",
        ),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name="fk_vendor_contacts_org_id_organizations",
        ),
        sa.ForeignKeyConstraint(
            ["vendor_id"],
            ["vendors.id"],
            name="fk_vendor_contacts_vendor_id_vendors",
        ),
        sa.ForeignKeyConstraint(
            ["registered_by"],
            ["users.id"],
            name="fk_vendor_contacts_registered_by_users",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_vendor_contacts"),
        sa.UniqueConstraint(
            "vendor_id",
            "kind",
            "value",
            name="uq_vendor_contacts_vendor_id_kind_value",
        ),
    )
    op.create_index(
        "ix_vendor_contacts_vendor_kind_active",
        "vendor_contacts",
        ["vendor_id", "kind"],
        unique=False,
        postgresql_where=sa.text("status = 'active'"),
    )

    op.create_table(
        "vendor_bank_accounts",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("vendor_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("account_enc", sa.LargeBinary(), nullable=False),
        sa.Column("account_hmac", sa.LargeBinary(), nullable=False),
        sa.Column("account_last4", postgresql.CHAR(length=4), nullable=False),
        sa.Column("ifsc", postgresql.CHAR(length=11), nullable=False),
        sa.Column("bank_name", sa.Text(), nullable=True),
        sa.Column("valid_during", postgresql.TSTZRANGE(), nullable=False),
        sa.Column("is_primary", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        # DEFERRED FK (D-003): -> fact_versions(id), add in M4.
        sa.Column("fact_version_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('active', 'superseded', 'revoked')",
            name="ck_vendor_bank_accounts_status_valid",
        ),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name="fk_vendor_bank_accounts_org_id_organizations",
        ),
        sa.ForeignKeyConstraint(
            ["vendor_id"],
            ["vendors.id"],
            name="fk_vendor_bank_accounts_vendor_id_vendors",
        ),
        postgresql.ExcludeConstraint(
            ("vendor_id", "="),
            ("valid_during", "&&"),
            where=sa.text("is_primary"),
            name="excl_vendor_bank_accounts_primary_valid_during",
            using="gist",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_vendor_bank_accounts"),
    )
    op.create_index(
        "ix_vendor_bank_accounts_vendor_id_account_hmac",
        "vendor_bank_accounts",
        ["vendor_id", "account_hmac"],
        unique=False,
    )

    op.create_table(
        "vendor_verification_secrets",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("vendor_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("secret_hash", sa.Text(), nullable=False),
        sa.Column("issued_via", sa.Text(), nullable=False),
        sa.Column("issued_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("rotated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("failed_attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('active', 'rotated', 'revoked')",
            name="ck_vendor_verification_secrets_status_valid",
        ),
        sa.CheckConstraint(
            "failed_attempts >= 0",
            name="ck_vendor_verification_secrets_failed_attempts_non_negative",
        ),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name="fk_vendor_verification_secrets_org_id_organizations",
        ),
        sa.ForeignKeyConstraint(
            ["vendor_id"],
            ["vendors.id"],
            name="fk_vendor_verification_secrets_vendor_id_vendors",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_vendor_verification_secrets"),
    )
    op.create_index(
        "uq_vendor_verification_secrets_vendor_active",
        "vendor_verification_secrets",
        ["vendor_id"],
        unique=True,
        postgresql_where=sa.text("status = 'active'"),
    )

    op.create_table(
        "bank_change_requests",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("vendor_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("requested_account_enc", sa.LargeBinary(), nullable=False),
        sa.Column("requested_account_hmac", sa.LargeBinary(), nullable=False),
        sa.Column("requested_last4", postgresql.CHAR(length=4), nullable=False),
        sa.Column("requested_ifsc", postgresql.CHAR(length=11), nullable=False),
        # DEFERRED FK (D-003): -> emails(id), add in M1 Part B.
        sa.Column("source_email_id", postgresql.UUID(as_uuid=True), nullable=True),
        # DEFERRED FK (D-003): -> fact_versions(id), add in M4.
        sa.Column("claim_fact_version_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        # DEFERRED FK (D-003): -> verification_sessions(id), add in M10/M14.
        sa.Column("verification_session_id", postgresql.UUID(as_uuid=True), nullable=True),
        # DEFERRED FK (D-003): -> approvals(id), add in M8.
        sa.Column("approval_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("applied_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("row_version", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            f"state IN ({BANK_CHANGE_STATES_SQL})",
            name="ck_bank_change_requests_state_valid",
        ),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name="fk_bank_change_requests_org_id_organizations",
        ),
        sa.ForeignKeyConstraint(
            ["vendor_id"],
            ["vendors.id"],
            name="fk_bank_change_requests_vendor_id_vendors",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_bank_change_requests"),
    )
    op.create_index(
        "uq_bank_change_requests_vendor_open",
        "bank_change_requests",
        ["vendor_id"],
        unique=True,
        postgresql_where=sa.text("state NOT IN ('APPLIED','REJECTED','CANCELLED','EXPIRED')"),
    )
    op.create_index(
        "ix_bank_change_requests_vendor_id_state",
        "bank_change_requests",
        ["vendor_id", "state"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_bank_change_requests_vendor_id_state", table_name="bank_change_requests")
    op.drop_index("uq_bank_change_requests_vendor_open", table_name="bank_change_requests")
    op.drop_table("bank_change_requests")

    op.drop_index(
        "uq_vendor_verification_secrets_vendor_active",
        table_name="vendor_verification_secrets",
    )
    op.drop_table("vendor_verification_secrets")

    op.drop_index(
        "ix_vendor_bank_accounts_vendor_id_account_hmac",
        table_name="vendor_bank_accounts",
    )
    op.drop_table("vendor_bank_accounts")

    op.drop_index("ix_vendor_contacts_vendor_kind_active", table_name="vendor_contacts")
    op.drop_table("vendor_contacts")

    op.drop_index("ix_vendors_legal_name_trgm", table_name="vendors")
    op.drop_index("uq_vendors_org_id_gstin_not_null", table_name="vendors")
    op.drop_table("vendors")

    op.drop_table("service_principals")
    op.drop_index("ix_sessions_expires_at", table_name="sessions")
    op.drop_index("ix_sessions_user_id", table_name="sessions")
    op.drop_table("sessions")
    op.drop_table("approval_limits")
    op.drop_table("user_roles")
    op.drop_table("users")
    op.drop_table("role_permissions")
    op.drop_table("permissions")
    op.drop_table("roles")
    op.drop_table("organizations")
