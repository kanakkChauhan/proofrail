"""Status changes the guard may make. Every other move belongs to a later step or a person."""

from app.domain.guard import GuardDecision, Verdict

GUARDABLE_STATUSES = frozenset({"VALIDATING", "EXTRACTION_REVIEW"})


def next_status(current: str, decision: GuardDecision) -> str | None:
    """Return the status after the guard runs, or None if the guard may not act."""
    if current not in GUARDABLE_STATUSES:
        return None
    if decision.verdict is Verdict.ADVANCE:
        return "VALIDATING"
    if decision.verdict is Verdict.REVIEW:
        return "EXTRACTION_REVIEW"
    return "DUPLICATE_BLOCKED" if "duplicate_invoice" in decision.reasons else "ON_HOLD"
