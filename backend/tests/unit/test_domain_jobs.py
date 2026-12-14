"""Unit tests for pure job retry rules."""

import pytest

from app.domain.jobs import failure_outcome, retry_delay_seconds


def test_delay_doubles_each_attempt_with_zero_jitter() -> None:
    delays = [retry_delay_seconds(n, jitter=0.0) for n in (1, 2, 3, 4)]
    assert delays == [2.5, 5.0, 10.0, 20.0]


def test_delay_stays_within_jitter_band() -> None:
    low = retry_delay_seconds(3, jitter=0.0)
    high = retry_delay_seconds(3, jitter=0.999)
    assert low == 10.0
    assert 10.0 < high < 20.0


def test_delay_is_capped() -> None:
    assert retry_delay_seconds(30, jitter=0.0) == 1800.0
    assert retry_delay_seconds(30, jitter=0.999) < 3600.0


@pytest.mark.parametrize("attempts", [0, -1])
def test_delay_rejects_non_positive_attempts(attempts: int) -> None:
    with pytest.raises(ValueError):
        retry_delay_seconds(attempts, jitter=0.5)


@pytest.mark.parametrize("jitter", [-0.1, 1.0, 2.0])
def test_delay_rejects_bad_jitter(jitter: float) -> None:
    with pytest.raises(ValueError):
        retry_delay_seconds(1, jitter=jitter)


def test_retryable_failure_retries_until_attempts_exhausted() -> None:
    assert failure_outcome(1, 5, retryable=True) == "retry"
    assert failure_outcome(4, 5, retryable=True) == "retry"
    assert failure_outcome(5, 5, retryable=True) == "dead"
    assert failure_outcome(6, 5, retryable=True) == "dead"


def test_non_retryable_failure_is_failed_immediately() -> None:
    assert failure_outcome(1, 5, retryable=False) == "failed"
