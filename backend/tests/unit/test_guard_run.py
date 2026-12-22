"""The guard's status moves are safe, and the audit adapter fits real signatures."""

from typing import Any

import pytest

from app.domain.guard import REQUIRED_FIELDS, ClaimView, Verdict
from app.services.guard_run import build_audit_kwargs, evaluate

PAYABLE = {
    "READY_FOR_PAYMENT",
    "AWAITING_APPROVAL",
    "APPROVED",
    "PAYMENT_IN_PROGRESS",
    "PAID_VERIFIED",
}
GOOD = [ClaimView(n, None, "valid", "anchored") for n in sorted(REQUIRED_FIELDS)]


def test_a_clean_invoice_advances_but_never_straight_to_payment() -> None:
    decision, target = evaluate("VALIDATING", GOOD, "AUTO")
    assert decision.verdict is Verdict.ADVANCE
    assert target not in PAYABLE


@pytest.mark.parametrize("status", ["VALIDATING", "EXTRACTION_REVIEW"])
def test_review_and_block_never_reach_a_payable_status(status: str) -> None:
    for tier in ("REVIEW", "BLOCK", "", "weird"):
        _, target = evaluate(status, GOOD, tier)
        assert target not in PAYABLE


def test_missing_or_stale_claims_never_advance() -> None:
    stale = [ClaimView(c.field, None, "invalidated", c.anchor_status) for c in GOOD]
    for claims in ([], stale):
        decision, target = evaluate("VALIDATING", claims, "AUTO")
        assert decision.verdict is Verdict.REVIEW
        assert target not in PAYABLE


@pytest.mark.parametrize("status", ["PAID_VERIFIED", "CANCELLED", "REJECTED", "junk"])
def test_terminal_and_unknown_statuses_do_not_move(status: str) -> None:
    assert evaluate(status, GOOD, "AUTO")[1] is None


def test_the_audit_adapter_uses_only_the_parameters_the_real_function_has() -> None:
    async def real(
        session: Any,
        *,
        org_id: Any,
        event_type: str,
        entity_type: str,
        entity_id: Any,
        payload: dict[str, Any],
        actor_type: str = "user",
    ) -> None:
        return None

    values = {
        "session": "S",
        "org_id": "O",
        "event_type": "e",
        "entity_type": "invoice",
        "entity_id": "I",
        "payload": {"a": 1},
        "actor_type": "system",
        "unused": 1,
    }
    kwargs = build_audit_kwargs(real, values)
    assert set(kwargs) == {
        "session",
        "org_id",
        "event_type",
        "entity_type",
        "entity_id",
        "payload",
        "actor_type",
    }


def test_the_audit_adapter_refuses_to_guess_a_required_parameter() -> None:
    async def odd(session: Any, mystery: str) -> None:
        return None

    with pytest.raises(TypeError, match="mystery"):
        build_audit_kwargs(odd, {"session": "S"})
