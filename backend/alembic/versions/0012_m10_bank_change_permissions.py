"""m10 part 2 dedicated bank_change permissions

Revision ID: 0012_m10_bank_change_permissions
Revises: 0011_m9_payments
Create Date: 2026-12-23 14:20:00.000000
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0012_m10_bank_change_permissions"
down_revision: str | Sequence[str] | None = "0011_m9_payments"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_PERMS = (
    ("bank_change.read", "Read vendor bank-change requests"),
    ("bank_change.create", "Submit vendor bank-change requests"),
    ("bank_change.verify", "Start and confirm bank-change verification sessions"),
    ("bank_change.apply", "Link approval and activate verified vendor bank account"),
    ("bank_change.reject", "Reject, flag fraud, or cancel bank-change requests"),
)


def upgrade() -> None:
    for key, desc in _PERMS:
        op.execute(
            f"INSERT INTO public.permissions (key, description) "
            f"VALUES ('{key}', '{desc}') ON CONFLICT (key) DO NOTHING"
        )
    keys_sql = ", ".join(f"'{k}'" for k, _ in _PERMS)
    op.execute(
        f"""
        INSERT INTO public.role_permissions (role_key, permission_key)
        SELECT 'org_admin', p.key
        FROM public.permissions AS p
        WHERE p.key IN ({keys_sql})
          AND EXISTS (SELECT 1 FROM public.roles WHERE key = 'org_admin')
        ON CONFLICT DO NOTHING
        """
    )


def downgrade() -> None:
    keys_sql = ", ".join(f"'{k}'" for k, _ in _PERMS)
    op.execute(f"DELETE FROM public.role_permissions WHERE permission_key IN ({keys_sql})")
    op.execute(f"DELETE FROM public.permissions WHERE key IN ({keys_sql})")
