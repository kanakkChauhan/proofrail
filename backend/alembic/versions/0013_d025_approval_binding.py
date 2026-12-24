"""d-025 bind approvals to subject_type/subject_id and consumed_at

Revision ID: 0013_d025_approval_binding
Revises: 0012_m10_bank_change_permissions
Create Date: 2026-12-23 18:10:00.000000
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0013_d025_approval_binding"
down_revision: str | Sequence[str] | None = "0012_m10_bank_change_permissions"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_UPGRADE_SQL = (
    """
    ALTER TABLE public.approvals
        ADD COLUMN IF NOT EXISTS subject_type text,
        ADD COLUMN IF NOT EXISTS subject_id uuid,
        ADD COLUMN IF NOT EXISTS consumed_at timestamptz
    """,
    """
    UPDATE public.approvals
    SET subject_type = 'invoice',
        subject_id = invoice_id
    WHERE subject_type IS NULL
    """,
    "ALTER TABLE public.approvals ALTER COLUMN invoice_id DROP NOT NULL",
    "ALTER TABLE public.approvals ALTER COLUMN subject_type SET NOT NULL",
    "ALTER TABLE public.approvals ALTER COLUMN subject_id SET NOT NULL",
    """
    ALTER TABLE public.approvals
        ADD CONSTRAINT approvals_subject_type_check
        CHECK (subject_type IN ('invoice', 'bank_change_request'))
    """,
    """
    ALTER TABLE public.approvals
        ADD CONSTRAINT approvals_invoice_subject_consistent_check
        CHECK (
            (subject_type = 'invoice' AND invoice_id = subject_id)
            OR (subject_type = 'bank_change_request' AND invoice_id IS NULL)
        )
    """,
    "DROP INDEX IF EXISTS public.approvals_invoice_epoch_active_key",
    """
    CREATE UNIQUE INDEX approvals_subject_epoch_active_key
        ON public.approvals (org_id, subject_type, subject_id, evidence_epoch)
        WHERE status IN ('pending', 'approved') AND consumed_at IS NULL
    """,
    "ALTER TABLE public.approval_decisions ALTER COLUMN invoice_id DROP NOT NULL",
)

_DOWNGRADE_SQL = (
    "ALTER TABLE public.approval_decisions ALTER COLUMN invoice_id SET NOT NULL",
    "DROP INDEX IF EXISTS public.approvals_subject_epoch_active_key",
    """
    CREATE UNIQUE INDEX approvals_invoice_epoch_active_key
        ON public.approvals (org_id, invoice_id, evidence_epoch)
        WHERE status IN ('pending', 'approved')
    """,
    (
        "ALTER TABLE public.approvals "
        "DROP CONSTRAINT IF EXISTS approvals_invoice_subject_consistent_check"
    ),
    "ALTER TABLE public.approvals DROP CONSTRAINT IF EXISTS approvals_subject_type_check",
    "ALTER TABLE public.approvals ALTER COLUMN invoice_id SET NOT NULL",
    """
    ALTER TABLE public.approvals
        DROP COLUMN IF EXISTS consumed_at,
        DROP COLUMN IF EXISTS subject_id,
        DROP COLUMN IF EXISTS subject_type
    """,
)


def upgrade() -> None:
    for stmt in _UPGRADE_SQL:
        op.execute(stmt)


def downgrade() -> None:
    for stmt in _DOWNGRADE_SQL:
        op.execute(stmt)
