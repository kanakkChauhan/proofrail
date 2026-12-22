"""Pure deterministic approval-limit tier parsing and resolution (integer paise only)."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from app.domain.errors import (
    PolicyAmbiguousError,
    PolicyMissingError,
    ValidationError,
)


def _require_non_negative_int(value: object, *, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValidationError(
            f"{field} must be a non-negative integer",
            details={"field": field, "reason": "expected_non_negative_int"},
        )
    return value


def _require_positive_int(value: object, *, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValidationError(
            f"{field} must be a positive integer",
            details={"field": field, "reason": "expected_positive_int"},
        )
    return value


@dataclass(frozen=True)
class ApprovalTier:
    """One amount band in integer paise: [min_paise, max_paise] (None max = unbounded)."""

    min_paise: int
    max_paise: int | None
    required_role: str
    min_approvals: int = 1

    def __post_init__(self) -> None:
        _require_non_negative_int(self.min_paise, field="min_paise")
        if self.max_paise is not None:
            _require_non_negative_int(self.max_paise, field="max_paise")
            if self.max_paise < self.min_paise:
                raise ValidationError(
                    "max_paise must be >= min_paise",
                    details={"field": "max_paise", "reason": "inverted_range"},
                )
        if not self.required_role.strip():
            raise ValidationError(
                "required_role cannot be empty",
                details={"field": "required_role", "reason": "empty_role"},
            )
        _require_positive_int(self.min_approvals, field="min_approvals")

    def matches(self, amount_paise: int) -> bool:
        """True if amount_paise falls within this tier's inclusive band."""
        if amount_paise < self.min_paise:
            return False
        return self.max_paise is None or amount_paise <= self.max_paise


@dataclass(frozen=True)
class ApprovalRequirement:
    """Deterministic approval requirement resolved from an active policy."""

    required_role: str
    min_approvals: int
    tier_index: int
    citation_ref: str | None = None


def parse_approval_tiers(rules_json: Mapping[str, object]) -> tuple[ApprovalTier, ...]:
    """Validate and parse structured approval_tiers from a policy rules_json mapping."""
    raw_tiers = rules_json.get("approval_tiers")
    if raw_tiers is None:
        return ()
    if not isinstance(raw_tiers, list):
        raise ValidationError(
            "approval_tiers must be a list",
            details={"field": "approval_tiers", "reason": "expected_list"},
        )
    parsed: list[ApprovalTier] = []
    for idx, item in enumerate(raw_tiers):
        if not isinstance(item, Mapping):
            raise ValidationError(
                "Each approval tier must be a mapping",
                details={"index": idx, "reason": "expected_mapping"},
            )
        min_raw = item.get("min_paise", 0)
        max_raw = item.get("max_paise")
        role_raw = item.get("required_role")
        min_approvals_raw = item.get("min_approvals", 1)
        if not isinstance(role_raw, str):
            raise ValidationError(
                "required_role must be a string",
                details={"index": idx, "field": "required_role"},
            )
        min_val = _require_non_negative_int(min_raw, field="min_paise")
        max_val = None if max_raw is None else _require_non_negative_int(max_raw, field="max_paise")
        approvals_val = _require_positive_int(min_approvals_raw, field="min_approvals")
        parsed.append(
            ApprovalTier(
                min_paise=min_val,
                max_paise=max_val,
                required_role=role_raw.strip(),
                min_approvals=approvals_val,
            )
        )
    return tuple(parsed)


def resolve_approval_requirement(
    amount_paise: int,
    tiers: Sequence[ApprovalTier],
    *,
    citation_ref: str | None = None,
) -> ApprovalRequirement:
    """Resolve the unique matching approval tier for amount_paise, failing closed.

    - 0 matching tiers -> PolicyMissingError (POLICY_MISSING)
    - >1 matching tiers -> PolicyAmbiguousError (POLICY_AMBIGUOUS)
    """
    _require_non_negative_int(amount_paise, field="amount_paise")
    matches: list[tuple[int, ApprovalTier]] = [
        (idx, tier) for idx, tier in enumerate(tiers) if tier.matches(amount_paise)
    ]
    if not matches:
        raise PolicyMissingError(
            "No active approval policy tier covers this invoice amount.",
            details={"reason": "no_matching_tier"},
        )
    if len(matches) > 1:
        raise PolicyAmbiguousError(
            "Multiple approval policy tiers match this invoice amount.",
            details={"reason": "overlapping_tiers", "match_count": len(matches)},
        )
    tier_index, matched = matches[0]
    return ApprovalRequirement(
        required_role=matched.required_role,
        min_approvals=matched.min_approvals,
        tier_index=tier_index,
        citation_ref=citation_ref,
    )
