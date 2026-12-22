"""PostgreSQL constraint tests for M1 Part A (identity and vendors)."""

from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import Range
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.locks import lock_in_order
from app.db.models import (
    ApprovalLimit,
    BankChangeRequest,
    FactVersion,
    Organization,
    Role,
    User,
    Vendor,
    VendorBankAccount,
    VendorContact,
    VendorVerificationSecret,
)

EXPECTED_ROLES = {
    "clerk",
    "approver",
    "controller",
    "vendor_admin",
    "auditor",
    "org_admin",
    "agent",
    "voice_worker",
}


async def _create_org(session: AsyncSession, slug_prefix: str = "org") -> Organization:
    org = Organization(name="Synthetic Corp", slug=f"{slug_prefix}-{uuid4().hex[:8]}")
    session.add(org)
    await session.flush()
    return org


async def _create_user(session: AsyncSession, org: Organization, email: str) -> User:
    user = User(
        org_id=org.id,
        email=email,
        display_name="Test User",
        password_hash="fake_argon2id_hash_placeholder",
        status="active",
    )
    session.add(user)
    await session.flush()
    return user


async def _create_fact_version(
    session: AsyncSession, org: Organization, entity_id: UUID, version_no: int = 1
) -> FactVersion:
    fv = FactVersion(
        org_id=org.id,
        entity_type="vendor_bank_account",
        entity_id=entity_id,
        fact_key="bank_account",
        version_no=version_no,
        value_json={"source": "test"},
        status="verified",
    )
    session.add(fv)
    await session.flush()
    return fv


async def _create_vendor(
    session: AsyncSession,
    org: Organization,
    code: str,
    gstin: str | None = None,
) -> Vendor:
    vendor = Vendor(
        org_id=org.id,
        code=code,
        legal_name=f"Synthetic Vendor {code}",
        gstin=gstin,
        status="active",
    )
    session.add(vendor)
    await session.flush()
    return vendor


async def test_seeded_roles_exist(db_session: AsyncSession) -> None:
    """Migration 0001 seeds all 8 static role keys."""
    result = await db_session.execute(select(Role.key))
    keys = set(result.scalars().all())
    assert EXPECTED_ROLES.issubset(keys)


async def test_users_citext_unique_and_status_check(db_session: AsyncSession) -> None:
    """users.email is case-insensitive unique per org and status is CHECK-enforced."""
    org = await _create_org(db_session, "users")
    await _create_user(db_session, org, "Alice@Synthetic.in")

    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            await _create_user(db_session, org, "alice@synthetic.in")

    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            db_session.add(
                User(
                    org_id=org.id,
                    email="badstatus@synthetic.in",
                    display_name="Bad Status",
                    password_hash="fake_argon2id_hash_placeholder",
                    status="suspended",
                )
            )
            await db_session.flush()


async def test_approval_limits_exclude_overlapping_ranges(db_session: AsyncSession) -> None:
    """approval_limits rejects overlapping validity windows and negative amounts."""
    org = await _create_org(db_session, "limits")
    user = await _create_user(db_session, org, "approver@synthetic.in")

    t1 = datetime(2026, 1, 1, tzinfo=UTC)
    t2 = datetime(2026, 6, 1, tzinfo=UTC)
    t3 = datetime(2026, 3, 1, tzinfo=UTC)
    t4 = datetime(2026, 9, 1, tzinfo=UTC)

    db_session.add(
        ApprovalLimit(
            org_id=org.id,
            user_id=user.id,
            limit_paise=10_000_000,
            valid_during=Range(t1, t2, bounds="[)"),
        )
    )
    await db_session.flush()

    # Non-overlapping window succeeds
    db_session.add(
        ApprovalLimit(
            org_id=org.id,
            user_id=user.id,
            limit_paise=20_000_000,
            valid_during=Range(t2, t4, bounds="[)"),
        )
    )
    await db_session.flush()

    # Overlapping window rejected by GiST EXCLUDE constraint
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            db_session.add(
                ApprovalLimit(
                    org_id=org.id,
                    user_id=user.id,
                    limit_paise=5_000_000,
                    valid_during=Range(t3, t4, bounds="[)"),
                )
            )
            await db_session.flush()

    # Negative paise rejected by CHECK constraint
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            db_session.add(
                ApprovalLimit(
                    org_id=org.id,
                    user_id=user.id,
                    limit_paise=-1,
                    valid_during=Range(
                        datetime(2027, 1, 1, tzinfo=UTC),
                        datetime(2027, 2, 1, tzinfo=UTC),
                        bounds="[)",
                    ),
                )
            )
            await db_session.flush()


async def test_vendors_partial_unique_gstin_and_status_check(db_session: AsyncSession) -> None:
    """vendors allows multiple NULL GSTINs, rejects duplicate non-NULL GSTINs per org."""
    org = await _create_org(db_session, "vendors")
    await _create_vendor(db_session, org, "V001", gstin=None)
    await _create_vendor(db_session, org, "V002", gstin=None)
    await _create_vendor(db_session, org, "V003", gstin="27AABCU9603R1ZM")

    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            await _create_vendor(db_session, org, "V004", gstin="27AABCU9603R1ZM")

    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            db_session.add(
                Vendor(
                    org_id=org.id,
                    code="V005",
                    legal_name="Invalid Status Vendor",
                    status="deleted",
                )
            )
            await db_session.flush()


async def test_vendor_contacts_checks_and_unique(db_session: AsyncSession) -> None:
    """vendor_contacts enforces UNIQUE(vendor_id, kind, value) and enum CHECKs."""
    org = await _create_org(db_session, "contacts")
    vendor = await _create_vendor(db_session, org, "VC01")
    now = datetime(2026, 12, 1, tzinfo=UTC)

    db_session.add(
        VendorContact(
            org_id=org.id,
            vendor_id=vendor.id,
            kind="phone",
            value="+910000000001",
            registered_at=now,
            registered_via="onboarding",
            status="active",
        )
    )
    await db_session.flush()

    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            db_session.add(
                VendorContact(
                    org_id=org.id,
                    vendor_id=vendor.id,
                    kind="phone",
                    value="+910000000001",
                    registered_at=now,
                    registered_via="onboarding",
                    status="active",
                )
            )
            await db_session.flush()

    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            db_session.add(
                VendorContact(
                    org_id=org.id,
                    vendor_id=vendor.id,
                    kind="phone",
                    value="+910000000002",
                    registered_at=now,
                    registered_via="from_email",
                    status="active",
                )
            )
            await db_session.flush()


async def test_vendor_bank_accounts_exclude_overlapping_primary(db_session: AsyncSession) -> None:
    """vendor_bank_accounts blocks overlapping primary windows but allows secondary ones."""
    org = await _create_org(db_session, "bankacct")
    vendor = await _create_vendor(db_session, org, "VB01")
    fv = await _create_fact_version(db_session, org, vendor.id)

    t1 = datetime(2026, 1, 1, tzinfo=UTC)
    t2 = datetime(2026, 12, 31, tzinfo=UTC)
    t3 = datetime(2026, 6, 1, tzinfo=UTC)

    db_session.add(
        VendorBankAccount(
            org_id=org.id,
            vendor_id=vendor.id,
            account_enc=b"fake_enc_1",
            account_hmac=b"fake_hmac_1",
            account_last4="0001",
            ifsc="TEST0000001",
            valid_during=Range(t1, t2, bounds="[)"),
            is_primary=True,
            fact_version_id=fv.id,
            status="active",
        )
    )
    await db_session.flush()

    # Overlapping non-primary account is allowed
    db_session.add(
        VendorBankAccount(
            org_id=org.id,
            vendor_id=vendor.id,
            account_enc=b"fake_enc_2",
            account_hmac=b"fake_hmac_2",
            account_last4="0002",
            ifsc="TEST0000001",
            valid_during=Range(t3, t2, bounds="[)"),
            is_primary=False,
            fact_version_id=fv.id,
            status="active",
        )
    )
    await db_session.flush()

    # Overlapping primary account is rejected
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            db_session.add(
                VendorBankAccount(
                    org_id=org.id,
                    vendor_id=vendor.id,
                    account_enc=b"fake_enc_3",
                    account_hmac=b"fake_hmac_3",
                    account_last4="0003",
                    ifsc="TEST0000001",
                    valid_during=Range(t3, t2, bounds="[)"),
                    is_primary=True,
                    fact_version_id=fv.id,
                    status="active",
                )
            )
            await db_session.flush()

    # Invalid status rejected by D-003 CHECK
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            db_session.add(
                VendorBankAccount(
                    org_id=org.id,
                    vendor_id=vendor.id,
                    account_enc=b"fake_enc_4",
                    account_hmac=b"fake_hmac_4",
                    account_last4="0004",
                    ifsc="TEST0000001",
                    valid_during=Range(t3, t2, bounds="[)"),
                    is_primary=False,
                    fact_version_id=fv.id,
                    status="inactive",
                )
            )
            await db_session.flush()


async def test_vendor_verification_secrets_partial_unique_active(db_session: AsyncSession) -> None:
    """vendor_verification_secrets allows at most one active secret per vendor."""
    org = await _create_org(db_session, "secrets")
    vendor = await _create_vendor(db_session, org, "VS01")
    now = datetime(2026, 12, 1, tzinfo=UTC)

    db_session.add(
        VendorVerificationSecret(
            org_id=org.id,
            vendor_id=vendor.id,
            secret_hash="fake_argon2id_secret_1",
            issued_via="onboarding",
            issued_at=now,
            status="active",
        )
    )
    db_session.add(
        VendorVerificationSecret(
            org_id=org.id,
            vendor_id=vendor.id,
            secret_hash="fake_argon2id_secret_old",
            issued_via="onboarding",
            issued_at=now,
            status="rotated",
        )
    )
    await db_session.flush()

    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            db_session.add(
                VendorVerificationSecret(
                    org_id=org.id,
                    vendor_id=vendor.id,
                    secret_hash="fake_argon2id_secret_2",
                    issued_via="rotation",
                    issued_at=now,
                    status="active",
                )
            )
            await db_session.flush()


async def test_bank_change_requests_partial_unique_open_and_state_check(
    db_session: AsyncSession,
) -> None:
    """bank_change_requests allows only one open request per vendor and checks state."""
    org = await _create_org(db_session, "bcr")
    vendor = await _create_vendor(db_session, org, "BCR01")
    fv = await _create_fact_version(db_session, org, vendor.id)

    # Closed (terminal) request does not block a new open request
    db_session.add(
        BankChangeRequest(
            org_id=org.id,
            vendor_id=vendor.id,
            requested_account_enc=b"fake_enc_old",
            requested_account_hmac=b"fake_hmac_old",
            requested_last4="0010",
            requested_ifsc="TEST0000002",
            claim_fact_version_id=fv.id,
            state="REJECTED",
        )
    )
    db_session.add(
        BankChangeRequest(
            org_id=org.id,
            vendor_id=vendor.id,
            requested_account_enc=b"fake_enc_open",
            requested_account_hmac=b"fake_hmac_open",
            requested_last4="0011",
            requested_ifsc="TEST0000002",
            claim_fact_version_id=fv.id,
            state="SUBMITTED",
        )
    )
    await db_session.flush()

    # Second concurrent open request is rejected by partial unique index
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            db_session.add(
                BankChangeRequest(
                    org_id=org.id,
                    vendor_id=vendor.id,
                    requested_account_enc=b"fake_enc_dup",
                    requested_account_hmac=b"fake_hmac_dup",
                    requested_last4="0012",
                    requested_ifsc="TEST0000002",
                    claim_fact_version_id=fv.id,
                    state="VERIFYING",
                )
            )
            await db_session.flush()

    # Invalid state rejected by CHECK constraint
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            db_session.add(
                BankChangeRequest(
                    org_id=org.id,
                    vendor_id=vendor.id,
                    requested_account_enc=b"fake_enc_bad",
                    requested_account_hmac=b"fake_hmac_bad",
                    requested_last4="0013",
                    requested_ifsc="TEST0000002",
                    claim_fact_version_id=fv.id,
                    state="APPROVED",
                )
            )
            await db_session.flush()


async def test_lock_in_order_acquires_canonical_advisory_locks(db_session: AsyncSession) -> None:
    """lock_in_order acquires advisory locks in canonical LOCK_ORDER on real Postgres."""
    org_id = uuid4()
    vendor_id = uuid4()

    acquired = await lock_in_order(db_session, vendor_id=vendor_id, org_id=org_id)
    assert acquired == (
        f"proofrail:lock:v1:organization:{org_id}",
        f"proofrail:lock:v1:vendor:{vendor_id}",
    )
