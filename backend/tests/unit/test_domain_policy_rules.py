"""Unit tests for pure approval-limit policy tier rules."""

import pytest

from app.domain.errors import (
    ErrorCode,
    PolicyAmbiguousError,
    PolicyMissingError,
    ValidationError,
)
from app.domain.policy_rules.limits import (
    ApprovalTier,
    parse_approval_tiers,
    resolve_approval_requirement,
)

SAMPLE_RULES: dict[str, object] = {
    "approval_tiers": [
        {"min_paise": 0, "max_paise": 5_000_000, "required_role": "approver", "min_approvals": 1},
        {
            "min_paise": 5_000_001,
            "max_paise": 50_000_000,
            "required_role": "controller",
            "min_approvals": 1,
        },
        {
            "min_paise": 50_000_001,
            "max_paise": None,
            "required_role": "org_admin",
            "min_approvals": 2,
        },
    ]
}


def test_parse_and_resolve_boundary_amounts() -> None:
    tiers = parse_approval_tiers(SAMPLE_RULES)
    assert len(tiers) == 3

    low = resolve_approval_requirement(5_000_000, tiers, citation_ref="AP-POL v1 §1")
    assert low.required_role == "approver"
    assert low.min_approvals == 1
    assert low.citation_ref == "AP-POL v1 §1"

    mid = resolve_approval_requirement(5_000_001, tiers)
    assert mid.required_role == "controller"

    high = resolve_approval_requirement(100_000_000, tiers)
    assert high.required_role == "org_admin"
    assert high.min_approvals == 2


def test_missing_tier_raises_policy_missing() -> None:
    tiers = (ApprovalTier(min_paise=10_000, max_paise=50_000, required_role="approver"),)
    with pytest.raises(PolicyMissingError) as exc_info:
        resolve_approval_requirement(100_000, tiers)
    assert exc_info.value.code == ErrorCode.POLICY_MISSING


def test_overlapping_tiers_raise_policy_ambiguous() -> None:
    tiers = (
        ApprovalTier(min_paise=0, max_paise=100_000, required_role="approver"),
        ApprovalTier(min_paise=50_000, max_paise=200_000, required_role="controller"),
    )
    with pytest.raises(PolicyAmbiguousError) as exc_info:
        resolve_approval_requirement(75_000, tiers)
    assert exc_info.value.code == ErrorCode.POLICY_AMBIGUOUS


def test_rejects_floats_bools_and_inverted_ranges() -> None:
    bad_rules: list[dict[str, object]] = [
        {"approval_tiers": "not-a-list"},
        {"approval_tiers": [{"min_paise": 10.5, "required_role": "approver"}]},
        {"approval_tiers": [{"min_paise": True, "required_role": "approver"}]},
        {"approval_tiers": [{"min_paise": 200, "max_paise": 100, "required_role": "approver"}]},
        {"approval_tiers": [{"min_paise": 0, "required_role": "approver", "min_approvals": 0}]},
    ]
    for payload in bad_rules:
        with pytest.raises(ValidationError):
            parse_approval_tiers(payload)
