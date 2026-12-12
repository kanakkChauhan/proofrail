"""Hash-chained audit writer and chain verifier (Spec §10.10, D-006)."""

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.audit import AuditEvent

AUDIT_HASH_DOMAIN = b"proofrail-audit-v1"
GENESIS_PREV_HASH = b"\x00" * 32
AUDIT_CHAIN_LOCK_NAMESPACE = "proofrail:audit-chain:v1"


@dataclass(frozen=True)
class AuditChainVerification:
    """Result of verifying an organization's hash-chained audit log."""

    valid: bool
    checked_count: int
    failed_seq: int | None = None
    reason: str | None = None


def format_audit_timestamp(dt: datetime) -> str:
    """Format a timezone-aware datetime as UTC ISO-8601 with microseconds and Z suffix."""
    if dt.tzinfo is None:
        raise ValueError("audit event created_at must be timezone-aware")
    return dt.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def compute_audit_row_hash(
    *,
    prev_hash: bytes,
    org_id: UUID,
    seq: int,
    event_type: str,
    actor_ref: str,
    subject_type: str,
    subject_id: UUID,
    payload: dict[str, Any],
    caused_by_event_id: UUID | None,
    request_id: str,
    created_at: datetime,
) -> bytes:
    """Compute SHA-256(domain || prev_hash || canonical_json_utf8) for an audit row."""
    if len(prev_hash) != 32:
        raise ValueError("prev_hash must be exactly 32 bytes")
    canonical_record: dict[str, Any] = {
        "actor_ref": actor_ref,
        "caused_by_event_id": (str(caused_by_event_id) if caused_by_event_id is not None else None),
        "created_at": format_audit_timestamp(created_at),
        "event_type": event_type,
        "org_id": str(org_id),
        "payload": payload,
        "request_id": request_id,
        "seq": seq,
        "subject_id": str(subject_id),
        "subject_type": subject_type,
    }
    canonical_bytes = json.dumps(
        canonical_record,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(AUDIT_HASH_DOMAIN + prev_hash + canonical_bytes).digest()


async def append_audit_event(
    session: AsyncSession,
    *,
    org_id: UUID,
    event_type: str,
    actor_ref: str,
    subject_type: str,
    subject_id: UUID,
    payload: dict[str, Any],
    request_id: str,
    caused_by_event_id: UUID | None = None,
    created_at: datetime | None = None,
) -> AuditEvent:
    """Append a hash-chained audit event within the caller's open transaction.

    Invariant: acquires a per-org transaction advisory lock before reading the
    previous row_hash, fetches nextval('audit_events_seq_seq') explicitly,
    computes row_hash over that seq and UTC created_at, and flushes without
    committing so the caller controls the transaction boundary.
    """
    lock_key = f"{AUDIT_CHAIN_LOCK_NAMESPACE}:{org_id}"
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:lock_key, 0))"),
        {"lock_key": lock_key},
    )

    latest_stmt = (
        select(AuditEvent.row_hash)
        .where(AuditEvent.org_id == org_id)
        .order_by(AuditEvent.seq.desc())
        .limit(1)
    )
    latest_hash = (await session.execute(latest_stmt)).scalar_one_or_none()
    prev_hash = bytes(latest_hash) if latest_hash is not None else GENESIS_PREV_HASH

    seq_res = await session.execute(text("SELECT nextval('audit_events_seq_seq')"))
    seq = int(seq_res.scalar_one())

    event_time = created_at.astimezone(UTC) if created_at is not None else datetime.now(UTC)
    row_hash = compute_audit_row_hash(
        prev_hash=prev_hash,
        org_id=org_id,
        seq=seq,
        event_type=event_type,
        actor_ref=actor_ref,
        subject_type=subject_type,
        subject_id=subject_id,
        payload=payload,
        caused_by_event_id=caused_by_event_id,
        request_id=request_id,
        created_at=event_time,
    )

    event = AuditEvent(
        org_id=org_id,
        seq=seq,
        event_type=event_type,
        actor_ref=actor_ref,
        subject_type=subject_type,
        subject_id=subject_id,
        payload=payload,
        caused_by_event_id=caused_by_event_id,
        request_id=request_id,
        prev_hash=prev_hash,
        row_hash=row_hash,
        created_at=event_time,
    )
    session.add(event)
    await session.flush()
    return event


async def verify_audit_chain(
    session: AsyncSession,
    org_id: UUID,
) -> AuditChainVerification:
    """Recompute and verify prev_hash linkage and row_hash for an org's audit chain.

    Invariant: seq is global so per-org gaps are normal; verification checks
    strict seq ordering, prev_hash continuity, and SHA-256 row_hash equality.
    """
    stmt = select(AuditEvent).where(AuditEvent.org_id == org_id).order_by(AuditEvent.seq.asc())
    rows = (await session.execute(stmt)).scalars().all()

    expected_prev = GENESIS_PREV_HASH
    checked = 0
    for row in rows:
        if bytes(row.prev_hash) != expected_prev:
            return AuditChainVerification(
                valid=False,
                checked_count=checked,
                failed_seq=row.seq,
                reason="prev_hash_mismatch",
            )
        expected_hash = compute_audit_row_hash(
            prev_hash=expected_prev,
            org_id=row.org_id,
            seq=row.seq,
            event_type=row.event_type,
            actor_ref=row.actor_ref,
            subject_type=row.subject_type,
            subject_id=row.subject_id,
            payload=row.payload,
            caused_by_event_id=row.caused_by_event_id,
            request_id=row.request_id,
            created_at=row.created_at,
        )
        if bytes(row.row_hash) != expected_hash:
            return AuditChainVerification(
                valid=False,
                checked_count=checked,
                failed_seq=row.seq,
                reason="row_hash_mismatch",
            )
        expected_prev = expected_hash
        checked += 1

    return AuditChainVerification(valid=True, checked_count=checked)
