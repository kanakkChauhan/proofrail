"""m9 verification sessions and deferred bank_change_requests fk

Revision ID: 0010_m9_bank_change_verification
Revises: 0009_m8_approvals
Create Date: 2026-12-22 19:30:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010_m9_bank_change_verification"
down_revision: str | Sequence[str] | None = "0009_m8_approvals"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_STATEMENTS = (
    """
    CREATE TABLE verification_sessions (
        id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        org_id uuid NOT NULL REFERENCES organizations(id),
        bank_change_request_id uuid NOT NULL REFERENCES bank_change_requests(id),
        vendor_id uuid NOT NULL REFERENCES vendors(id),
        channel text NOT NULL,
        target_contact text NOT NULL,
        status text NOT NULL DEFAULT 'pending',
        challenge_code_hash text NOT NULL,
        attempts integer NOT NULL DEFAULT 0,
        max_attempts integer NOT NULL DEFAULT 3,
        expires_at timestamptz NOT NULL,
        verified_at timestamptz,
        created_by uuid REFERENCES users(id),
        created_at timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT verification_sessions_channel_check
            CHECK (channel IN ('phone_callback', 'email_otp', 'dtmf_pin')),
        CONSTRAINT verification_sessions_status_check
            CHECK (status IN ('pending', 'verified', 'failed', 'expired')),
        CONSTRAINT verification_sessions_attempts_non_negative
            CHECK (attempts >= 0 AND max_attempts >= 1)
    )
    """,
    "CREATE INDEX verification_sessions_org_bcr_idx "
    "ON verification_sessions (org_id, bank_change_request_id, created_at DESC)",
    "GRANT SELECT, INSERT, UPDATE ON verification_sessions TO proofrail_app",
    """
    ALTER TABLE bank_change_requests
        ADD CONSTRAINT fk_bank_change_requests_verification_session_id
        FOREIGN KEY (verification_session_id) REFERENCES verification_sessions(id)
    """,
)


def _copy_tenant_policy(conn: sa.Connection) -> None:
    row = conn.execute(
        sa.text(
            "SELECT policyname, array_to_string(roles, ','), qual, with_check "
            "FROM pg_policies WHERE schemaname = 'public' AND tablename = 'approvals' "
            "ORDER BY (cmd = 'ALL') DESC, policyname LIMIT 1"
        )
    ).first()
    if row is None:
        raise RuntimeError("approvals has no RLS policy to copy")
    name, roles, qual, check = row
    target = "" if roles in ("", "public") else f" TO {roles}"
    op.execute("ALTER TABLE verification_sessions ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE verification_sessions FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {name} ON verification_sessions{target} "
        f"USING ({qual}) WITH CHECK ({check or qual})"
    )


def upgrade() -> None:
    for statement in _STATEMENTS:
        op.execute(statement)
    _copy_tenant_policy(op.get_bind())


def downgrade() -> None:
    op.execute(
        "ALTER TABLE bank_change_requests "
        "DROP CONSTRAINT IF EXISTS fk_bank_change_requests_verification_session_id"
    )
    op.execute("DROP TABLE IF EXISTS verification_sessions")
