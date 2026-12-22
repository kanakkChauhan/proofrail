"""Unit tests for M7 pure agent allowlist and deterministic citation grounding."""

import pytest

from app.domain.agent import (
    ObservedClaim,
    ProposalDraft,
    validate_proposal_citations,
    validate_proposal_payload,
    validate_tool_call,
)
from app.domain.errors import ValidationError


def test_tool_allowlist_and_scope_spoofing_guard() -> None:
    name, args = validate_tool_call("get_invoice_summary", {})
    assert name == "get_invoice_summary"
    assert args == {}

    name, args = validate_tool_call("search_policy", {"query": "  approval limit ", "limit": 3})
    assert name == "search_policy"
    assert args == {"query": "approval limit", "limit": 3}

    for bad_tool in ("approve_invoice", "pay_invoice", "update_bank_account", "execute_sql"):
        with pytest.raises(ValidationError):
            validate_tool_call(bad_tool, {})

    for spoof in ({"org_id": "x"}, {"invoice_id": "y"}, {"user_id": "z"}):
        with pytest.raises(ValidationError):
            validate_tool_call("get_invoice_summary", spoof)

    with pytest.raises(ValidationError):
        validate_tool_call("search_policy", {"query": "x", "limit": 10})


def test_proposal_validation_and_grounding_checks() -> None:
    draft = validate_proposal_payload(
        {
            "proposal_type": "recommend_ready_for_payment",
            "summary": "All amounts match PO and GRN.",
            "rationale": "Exact match backed by anchored claims and active policy.",
            "cited_claim_ids": ["c-1", "c-1"],
            "cited_policy_refs": ["AP-POL v1 §1"],
        }
    )
    assert draft.cited_claim_ids == ("c-1",)

    valid_map = {
        "c-1": ObservedClaim("c-1", status="valid", anchor_status="anchored", evidence_epoch=2)
    }
    ok = validate_proposal_citations(
        draft,
        current_epoch=2,
        observed_claims=valid_map,
        observed_policy_refs=["AP-POL v1 §1"],
    )
    assert ok.grounded is True
    assert ok.guard_status == "verified_grounded"

    # Unanchored, stale, invalidated, and unknown claims fail closed
    for bad_claim in (
        {},
        {
            "c-1": ObservedClaim(
                "c-1", status="invalidated", anchor_status="anchored", evidence_epoch=2
            )
        },
        {"c-1": ObservedClaim("c-1", status="valid", anchor_status="unanchored", evidence_epoch=2)},
        {"c-1": ObservedClaim("c-1", status="valid", anchor_status="anchored", evidence_epoch=1)},
    ):
        res = validate_proposal_citations(
            draft,
            current_epoch=2,
            observed_claims=bad_claim,
            observed_policy_refs=["AP-POL v1 §1"],
        )
        assert res.grounded is False
        assert res.guard_status == "blocked_ungrounded"

    # Ready-for-payment proposal missing policy ref fails closed
    no_policy = ProposalDraft(
        proposal_type="recommend_ready_for_payment",
        summary="Ready.",
        rationale="Claim ok but no policy ref.",
        cited_claim_ids=("c-1",),
        cited_policy_refs=(),
        payload_json={},
    )
    res_pol = validate_proposal_citations(
        no_policy,
        current_epoch=2,
        observed_claims=valid_map,
        observed_policy_refs=[],
    )
    assert res_pol.grounded is False
    assert res_pol.guard_status == "blocked_policy_missing"
