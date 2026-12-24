"""Deterministic SHA-256 sealing and offline verification for AP evidence packs (M11)."""

import hashlib
import json
from dataclasses import dataclass
from typing import Any

PACK_HASH_DOMAIN = b"proofrail-evidence-pack-v1"
PACK_VERSION = "v1"

FORBIDDEN_SECRET_KEYS = frozenset(
    {
        "account_enc",
        "requested_account_enc",
        "account_number",
        "challenge_code",
        "challenge_code_hash",
        "password_hash",
        "secret_hash",
    }
)


@dataclass(frozen=True)
class EvidencePackVerification:
    """Result of verifying a sealed evidence pack offline."""

    valid: bool
    computed_sha256_hex: str
    reason: str | None = None


def _contains_forbidden_key(obj: Any) -> str | None:
    if isinstance(obj, dict):
        for key, value in obj.items():
            if str(key) in FORBIDDEN_SECRET_KEYS:
                return str(key)
            found = _contains_forbidden_key(value)
            if found is not None:
                return found
    elif isinstance(obj, list):
        for item in obj:
            found = _contains_forbidden_key(item)
            if found is not None:
                return found
    return None


def canonicalize_pack(pack_json: dict[str, Any]) -> bytes:
    """Serialize pack_json into deterministic compact UTF-8 JSON bytes."""
    return json.dumps(
        pack_json,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")


def compute_evidence_pack_sha256(pack_json: dict[str, Any]) -> bytes:
    """Compute SHA-256(domain || canonical_json_utf8) after checking for forbidden keys."""
    forbidden = _contains_forbidden_key(pack_json)
    if forbidden is not None:
        raise ValueError(f"Evidence pack contains forbidden secret field: {forbidden}")
    return hashlib.sha256(PACK_HASH_DOMAIN + canonicalize_pack(pack_json)).digest()


def verify_evidence_pack(
    *,
    pack_json: dict[str, Any],
    expected_sha256: bytes,
) -> EvidencePackVerification:
    """Verify hash integrity, schema version, secret hygiene, and audit seq monotonicity."""
    forbidden = _contains_forbidden_key(pack_json)
    if forbidden is not None:
        return EvidencePackVerification(
            valid=False,
            computed_sha256_hex="",
            reason=f"forbidden_field:{forbidden}",
        )
    computed = hashlib.sha256(PACK_HASH_DOMAIN + canonicalize_pack(pack_json)).digest()
    computed_hex = computed.hex()
    if len(expected_sha256) != 32 or computed != expected_sha256:
        return EvidencePackVerification(
            valid=False,
            computed_sha256_hex=computed_hex,
            reason="sha256_mismatch",
        )
    if pack_json.get("pack_version") != PACK_VERSION:
        return EvidencePackVerification(
            valid=False,
            computed_sha256_hex=computed_hex,
            reason="unsupported_pack_version",
        )
    if pack_json.get("audit_chain_valid") is not True:
        return EvidencePackVerification(
            valid=False,
            computed_sha256_hex=computed_hex,
            reason="audit_chain_not_valid",
        )
    audit_events = pack_json.get("audit_events")
    if not isinstance(audit_events, list):
        return EvidencePackVerification(
            valid=False,
            computed_sha256_hex=computed_hex,
            reason="missing_audit_events",
        )
    prev_seq = -1
    for ev in audit_events:
        if not isinstance(ev, dict) or not isinstance(ev.get("seq"), int):
            return EvidencePackVerification(
                valid=False,
                computed_sha256_hex=computed_hex,
                reason="invalid_audit_event_entry",
            )
        if ev["seq"] <= prev_seq:
            return EvidencePackVerification(
                valid=False,
                computed_sha256_hex=computed_hex,
                reason="non_monotonic_audit_seq",
            )
        prev_seq = ev["seq"]
    return EvidencePackVerification(valid=True, computed_sha256_hex=computed_hex)
