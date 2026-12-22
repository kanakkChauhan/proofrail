"""Unit tests for M8 approval domain rules: SoD, agent ban, epoch, and claims."""

from uuid import uuid4

import pytest

from app.domain.approvals import (
    PolicyClaimSnapshot,
    resolve_policy_from_claims,
    validate_approval_decision_guards,
)
from app.domain.errors import (
    ForbiddenError,
    IllegalTransitionError,
    PolicyMissingError,
    VersionConflictError,
)


def test_resolve_policy_from_claims_requires_matching_epoch() -> None:
    cid = uuid4()
    claims = (
        PolicyClaimSnapshot(
            claim_id=cid,
            field="policy:AP-LIMITS",
            value_raw="AP-LIMITS v1 §1 (controller, dual)",
            evidence_epoch=2,
        ),
    )
    resolved = resolve_policy_from_claims(claims, current_epoch=2)
    assert resolved.required_role == "controller"
    assert resolved.min_approvals == 2
    assert resolved.claim_ids == (cid,)

    with pytest.raises(PolicyMissingError):
        resolve_policy_from_claims(claims, current_epoch=3)


def test_decision_guards_enforce_sod_agent_ban_epoch_and_duplicates() -> None:
    creator = uuid4()
    extractor = uuid4()
    approver = uuid4()

    with pytest.raises(ForbiddenError):
        validate_approval_decision_guards(
            actor_type="agent",
            decision="approve",
            actor_user_id=approver,
            invoice_created_by=creator,
            invoice_extracted_by=extractor,
            approval_status="pending",
            approval_epoch=1,
            invoice_epoch=1,
            already_decided=False,
        )

    with pytest.raises(ForbiddenError):
        validate_approval_decision_guards(
            actor_type="human",
            decision="approve",
            actor_user_id=creator,
            invoice_created_by=creator,
            invoice_extracted_by=extractor,
            approval_status="pending",
            approval_epoch=1,
            invoice_epoch=1,
            already_decided=False,
        )

    with pytest.raises(ForbiddenError):
        validate_approval_decision_guards(
            actor_type="human",
            decision="approve",
            actor_user_id=extractor,
            invoice_created_by=creator,
            invoice_extracted_by=extractor,
            approval_status="pending",
            approval_epoch=1,
            invoice_epoch=1,
            already_decided=False,
        )

    with pytest.raises(VersionConflictError):
        validate_approval_decision_guards(
            actor_type="human",
            decision="approve",
            actor_user_id=approver,
            invoice_created_by=creator,
            invoice_extracted_by=extractor,
            approval_status="pending",
            approval_epoch=1,
            invoice_epoch=2,
            already_decided=False,
        )

    with pytest.raises(VersionConflictError):
        validate_approval_decision_guards(
            actor_type="human",
            decision="approve",
            actor_user_id=approver,
            invoice_created_by=creator,
            invoice_extracted_by=extractor,
            approval_status="pending",
            approval_epoch=1,
            invoice_epoch=1,
            already_decided=True,
        )

    with pytest.raises(IllegalTransitionError):
        validate_approval_decision_guards(
            actor_type="human",
            decision="approve",
            actor_user_id=approver,
            invoice_created_by=creator,
            invoice_extracted_by=extractor,
            approval_status="approved",
            approval_epoch=1,
            invoice_epoch=1,
            already_decided=False,
        )
