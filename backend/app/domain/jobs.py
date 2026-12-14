"""Pure job retry and failure rules (no I/O, no framework imports)."""

from typing import Literal

JOB_BACKOFF_BASE_SECONDS = 5
JOB_BACKOFF_CAP_SECONDS = 3600

FailureOutcome = Literal["retry", "dead", "failed"]


def retry_delay_seconds(
    attempts: int,
    *,
    jitter: float,
    base_seconds: int = JOB_BACKOFF_BASE_SECONDS,
    cap_seconds: int = JOB_BACKOFF_CAP_SECONDS,
) -> float:
    """Delay before the next attempt: base * 2^(attempts-1), capped, then jittered.

    `attempts` is the number of attempts already made (>= 1). `jitter` must be in
    [0, 1) and is injected so the rule stays deterministic; the delay lands in
    [0.5, 1.0) of the capped exponential value.
    """
    if attempts < 1:
        raise ValueError("attempts must be at least 1")
    if not 0.0 <= jitter < 1.0:
        raise ValueError("jitter must be in [0, 1)")
    raw = min(base_seconds * (1 << min(attempts - 1, 30)), cap_seconds)
    return raw * (0.5 + 0.5 * jitter)


def failure_outcome(attempts: int, max_attempts: int, *, retryable: bool) -> FailureOutcome:
    """Decide what happens after a handler failure.

    Non-retryable failures end in 'failed'. Retryable ones are re-queued ('retry')
    until the attempts are used up, then become 'dead' (dead-letter).
    """
    if not retryable:
        return "failed"
    return "retry" if attempts < max_attempts else "dead"


class PermanentJobError(Exception):
    """Raised by a handler for a failure that retrying cannot fix.

    The message is stored in jobs.last_error, so it must never contain secrets,
    PINs, or raw account numbers.
    """
