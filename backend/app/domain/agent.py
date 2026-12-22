"""Pure agent allowlist, argument validation, and citation-grounding rules (M7)."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from app.domain.errors import ValidationError

ALLOWED_READ_TOOLS: frozenset[str] = frozenset(
    {
        "get_invoice_summary",
        "get_po_and_grn",
        "get_claims_and_evidence",
        "search_policy",
        "get_matching_snapshot",
        "get_audit_history",
    }
)

ALLOWED_PROPOSAL_TYPES: frozenset[str] = frozenset(
    {
        "route_to_exception",
        "request_human_review",
        "recommend_ready_for_payment",
        "flag_bank_change_risk",
        "request_missing_evidence",
    }
)

_FORBIDDEN_TENANT_KEYS: frozenset[str] = frozenset({"org_id", "invoice_id", "user_id"})


@dataclass(frozen=True)
class ObservedClaim:
    """Claim metadata seen in tool outputs during the current agent run."""

    claim_id: str
    status: str
    anchor_status: str
    evidence_epoch: int


@dataclass(frozen=True)
class ProposalDraft:
    """Validated structured proposal emitted by the model."""

    proposal_type: str
    summary: str
    rationale: str
    cited_claim_ids: tuple[str, ...]
    cited_policy_refs: tuple[str, ...]
    payload_json: dict[str, Any]


@dataclass(frozen=True)
class CitationCheckResult:
    """Deterministic grounding check result for an agent proposal."""

    grounded: bool
    guard_status: str
    reasons: tuple[str, ...]


def validate_tool_call(tool_name: object, args: object) -> tuple[str, dict[str, Any]]:
    """Enforce closed read-only tool allowlist and reject spoofed tenant/invoice args."""
    if not isinstance(tool_name, str) or tool_name not in ALLOWED_READ_TOOLS:
        raise ValidationError(
            "Requested agent tool is not in the read-only allowlist.",
            details={"reason": "tool_not_allowed", "tool_name": str(tool_name)[:64]},
        )
    if args is None:
        raw_args: dict[str, Any] = {}
    elif isinstance(args, Mapping):
        raw_args = {str(k): v for k, v in args.items()}
    else:
        raise ValidationError(
            "Tool args must be a JSON object.",
            details={"reason": "invalid_tool_args"},
        )

    bad_keys = sorted(_FORBIDDEN_TENANT_KEYS.intersection(raw_args))
    if bad_keys:
        raise ValidationError(
            "Tool args may not override org_id, invoice_id, or user_id.",
            details={"reason": "forbidden_scope_arg", "keys": bad_keys},
        )

    if tool_name == "search_policy":
        extra = sorted(set(raw_args) - {"query", "limit"})
        if extra:
            raise ValidationError(
                "Unexpected args for search_policy.",
                details={"reason": "unexpected_tool_args", "keys": extra},
            )
        query = raw_args.get("query")
        if not isinstance(query, str) or not query.strip() or len(query.strip()) > 200:
            raise ValidationError(
                "search_policy.query must be a non-empty string up to 200 chars.",
                details={"reason": "invalid_search_query"},
            )
        limit_raw = raw_args.get("limit", 3)
        if (
            isinstance(limit_raw, bool)
            or not isinstance(limit_raw, int)
            or not (1 <= limit_raw <= 5)
        ):
            raise ValidationError(
                "search_policy.limit must be an integer between 1 and 5.",
                details={"reason": "invalid_search_limit"},
            )
        return tool_name, {"query": query.strip(), "limit": limit_raw}

    if raw_args:
        raise ValidationError(
            f"{tool_name} takes no arguments.",
            details={"reason": "unexpected_tool_args", "keys": sorted(raw_args)},
        )
    return tool_name, {}


def _string_tuple(value: object, *, field: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(x, str) and x.strip() for x in value):
        raise ValidationError(
            f"{field} must be a list of non-empty strings.",
            details={"reason": "invalid_citation_list", "field": field},
        )
    return tuple(dict.fromkeys(x.strip() for x in value))


def validate_proposal_payload(raw: object) -> ProposalDraft:
    """Validate the JSON shape of a model proposal (never trusts prose)."""
    if not isinstance(raw, Mapping):
        raise ValidationError(
            "Proposal must be a JSON object.",
            details={"reason": "invalid_proposal"},
        )
    ptype = raw.get("proposal_type")
    if not isinstance(ptype, str) or ptype not in ALLOWED_PROPOSAL_TYPES:
        raise ValidationError(
            "Unsupported proposal_type.",
            details={"reason": "invalid_proposal_type"},
        )
    summary = raw.get("summary")
    rationale = raw.get("rationale")
    if not isinstance(summary, str) or not summary.strip() or len(summary.strip()) > 300:
        raise ValidationError(
            "Proposal summary must be 1..300 characters.",
            details={"reason": "invalid_proposal_summary"},
        )
    if not isinstance(rationale, str) or not rationale.strip() or len(rationale.strip()) > 2000:
        raise ValidationError(
            "Proposal rationale must be 1..2000 characters.",
            details={"reason": "invalid_proposal_rationale"},
        )
    cited_claims = _string_tuple(raw.get("cited_claim_ids", []), field="cited_claim_ids")
    cited_policies = _string_tuple(raw.get("cited_policy_refs", []), field="cited_policy_refs")
    payload_raw = raw.get("payload_json", {})
    if not isinstance(payload_raw, Mapping):
        raise ValidationError(
            "proposal.payload_json must be a JSON object.",
            details={"reason": "invalid_proposal_payload"},
        )
    return ProposalDraft(
        proposal_type=ptype,
        summary=summary.strip(),
        rationale=rationale.strip(),
        cited_claim_ids=cited_claims,
        cited_policy_refs=cited_policies,
        payload_json={str(k): v for k, v in payload_raw.items()},
    )


def validate_proposal_citations(
    proposal: ProposalDraft,
    *,
    current_epoch: int,
    observed_claims: Mapping[str, ObservedClaim],
    observed_policy_refs: Sequence[str],
) -> CitationCheckResult:
    """Deterministically verify every claim ID and policy citation in a proposal."""
    reasons: list[str] = []
    policy_set = set(observed_policy_refs)

    for cid in proposal.cited_claim_ids:
        claim = observed_claims.get(cid)
        if claim is None:
            reasons.append(f"unknown_claim:{cid}")
        elif claim.status != "valid":
            reasons.append(f"invalidated_claim:{cid}")
        elif claim.anchor_status != "anchored":
            reasons.append(f"unanchored_claim:{cid}")
        elif claim.evidence_epoch != current_epoch:
            reasons.append(f"stale_epoch_claim:{cid}")

    for pref in proposal.cited_policy_refs:
        if pref not in policy_set:
            reasons.append(f"unknown_policy_ref:{pref}")

    if reasons:
        return CitationCheckResult(
            grounded=False,
            guard_status="blocked_ungrounded",
            reasons=tuple(reasons),
        )

    if proposal.proposal_type == "recommend_ready_for_payment":
        missing: list[str] = []
        if not proposal.cited_claim_ids:
            missing.append("missing_claim_citation")
        if not proposal.cited_policy_refs:
            missing.append("missing_policy_citation")
        if missing:
            return CitationCheckResult(
                grounded=False,
                guard_status=(
                    "blocked_policy_missing"
                    if "missing_policy_citation" in missing
                    else "blocked_ungrounded"
                ),
                reasons=tuple(missing),
            )

    return CitationCheckResult(
        grounded=True,
        guard_status="verified_grounded",
        reasons=(),
    )
