"""m12 dedicated vendor master and background job enqueue permissions

Revision ID: 0015_m12_vendor_perms
Revises: 0014_m11_evidence_ledger
Create Date: 2026-12-24 17:10:00.000000
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0015_m12_vendor_perms"
down_revision: str | Sequence[str] | None = "0014_m11_evidence_ledger"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_PERMS = (
    ("vendor.read", "Read vendor master records, contacts, and masked bank accounts"),
    ("vendor.manage", "Create vendors, change vendor status, and manage vendor contacts"),
    ("jobs.enqueue", "Enqueue background maintenance jobs for reconciliation and ledger"),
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
