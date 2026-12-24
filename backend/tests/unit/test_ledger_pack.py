"""Unit tests for M11 canonical evidence pack hashing and offline verification."""

import copy
from typing import Any

import pytest

from app.ledger.pack import compute_evidence_pack_sha256, verify_evidence_pack


def _sample_pack() -> dict[str, Any]:
    return {
        "pack_version": "v1",
        "org_id": "00000000-0000-0000-0000-000000000001",
        "audit_chain_valid": True,
        "invoice": {"id": "inv-1", "grand_total_paise": 100_000},
        "audit_events": [
            {"seq": 10, "event_type": "invoice.approved"},
            {"seq": 15, "event_type": "payment.confirmed"},
        ],
    }


def test_evidence_pack_deterministic_hash_and_tamper_detection() -> None:
    pack = _sample_pack()
    d1 = compute_evidence_pack_sha256(pack)
    d2 = compute_evidence_pack_sha256(copy.deepcopy(pack))
    assert len(d1) == 32
    assert d1 == d2

    ok = verify_evidence_pack(pack_json=pack, expected_sha256=d1)
    assert ok.valid is True
    assert ok.computed_sha256_hex == d1.hex()

    # Mutate amount by 1 paise -> fails closed with sha256_mismatch
    tampered = copy.deepcopy(pack)
    tampered["invoice"]["grand_total_paise"] = 100_001
    bad = verify_evidence_pack(pack_json=tampered, expected_sha256=d1)
    assert bad.valid is False
    assert bad.reason == "sha256_mismatch"


def test_evidence_pack_rejects_forbidden_secret_keys_and_bad_seq() -> None:
    leaky = _sample_pack()
    leaky["vendor"] = {"account_enc": "should-never-appear"}
    with pytest.raises(ValueError, match="forbidden secret field"):
        compute_evidence_pack_sha256(leaky)

    bad_seq = _sample_pack()
    bad_seq["audit_events"] = [{"seq": 20}, {"seq": 10}]
    digest = compute_evidence_pack_sha256(bad_seq)
    res = verify_evidence_pack(pack_json=bad_seq, expected_sha256=digest)
    assert res.valid is False
    assert res.reason == "non_monotonic_audit_seq"
