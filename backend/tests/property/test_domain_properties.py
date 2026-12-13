"""Hypothesis property tests for Money and Indian identifier invariants."""

from decimal import ROUND_HALF_UP, Decimal

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from app.domain.errors import ValidationError
from app.domain.indian_ids import (
    UNVERIFIED_GST_STATE_CODES,
    validate_bank_account_number,
    validate_gstin_structure,
    validate_ifsc,
    validate_pan,
)
from app.domain.money import Money

_PAISE = st.integers(min_value=-(10**14), max_value=10**14)
_BPS = st.integers(min_value=-100_000, max_value=100_000)
_UPPER_ALPHA = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
_ALNUM = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
_ENTITY_CHARS = "123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
_DIGITS = "0123456789"

_PAN_STRAT = st.builds(
    lambda a, b, c: f"{a}{b}{c}",
    st.text(alphabet=_UPPER_ALPHA, min_size=5, max_size=5),
    st.text(alphabet=_DIGITS, min_size=4, max_size=4),
    st.text(alphabet=_UPPER_ALPHA, min_size=1, max_size=1),
)

_IFSC_STRAT = st.builds(
    lambda bank, branch: f"{bank}0{branch}",
    st.text(alphabet=_UPPER_ALPHA, min_size=4, max_size=4),
    st.text(alphabet=_ALNUM, min_size=6, max_size=6),
)

_GSTIN_STRAT = st.builds(
    lambda state, pan, entity, check: f"{state}{pan}{entity}Z{check}",
    st.sampled_from(sorted(UNVERIFIED_GST_STATE_CODES)),
    _PAN_STRAT,
    st.sampled_from(list(_ENTITY_CHARS)),
    st.sampled_from(list(_ALNUM)),
)


@settings(max_examples=200, deadline=None)
@given(a=_PAISE, b=_PAISE, c=_PAISE)
def test_money_addition_commutative_and_associative(a: int, b: int, c: int) -> None:
    """Money addition is commutative and associative."""
    ma, mb, mc = Money(a), Money(b), Money(c)
    assert ma + mb == mb + ma
    assert (ma + mb) + mc == ma + (mb + mc)


@settings(max_examples=200, deadline=None)
@given(a=_PAISE, b=_PAISE)
def test_money_add_then_subtract_round_trip(a: int, b: int) -> None:
    """a + b - b == a for all integer paise amounts."""
    ma, mb = Money(a), Money(b)
    assert (ma + mb) - mb == ma


@settings(max_examples=200, deadline=None)
@given(amount=_PAISE, symbol=st.booleans())
def test_format_inr_preserves_all_digits(amount: int, symbol: bool) -> None:
    """format_inr preserves sign and every decimal digit of abs(amount_paise)."""
    formatted = Money(amount).format_inr(symbol=symbol)
    assert formatted.startswith("-") == (amount < 0)
    digits_only = "".join(ch for ch in formatted if ch.isdigit())
    assert digits_only == f"{abs(amount):03d}"


@settings(max_examples=200, deadline=None)
@given(amount=_PAISE, rate_bp=_BPS)
def test_apply_bps_matches_decimal_half_up_without_floats(amount: int, rate_bp: int) -> None:
    """apply_bps always produces exact int paise matching Decimal ROUND_HALF_UP."""
    result = Money(amount).apply_bps(rate_bp)
    assert type(result.amount_paise) is int
    expected = int(
        ((Decimal(amount) * Decimal(rate_bp)) / Decimal(10_000)).quantize(
            Decimal(1),
            rounding=ROUND_HALF_UP,
        )
    )
    assert result.amount_paise == expected


@settings(max_examples=200, deadline=None)
@given(
    pan=_PAN_STRAT,
    ifsc=_IFSC_STRAT,
    acct=st.text(alphabet=_DIGITS, min_size=9, max_size=18),
)
def test_pan_ifsc_and_account_invariants(pan: str, ifsc: str, acct: str) -> None:
    """Valid PAN, IFSC (case-insensitive), and 9..18 digit accounts normalize cleanly."""
    assert validate_pan(pan.lower()) == pan
    assert validate_ifsc(ifsc.lower()) == ifsc
    assert validate_bank_account_number(acct) == acct


@settings(max_examples=200, deadline=None)
@given(
    gstin=_GSTIN_STRAT,
    bad_z=st.sampled_from([c for c in _ALNUM if c != "Z"]),
    extra_char=st.sampled_from(list(_ALNUM)),
)
def test_gstin_structure_rejects_z_mutation_and_length_mutation(
    gstin: str,
    bad_z: str,
    extra_char: str,
) -> None:
    """Valid GSTIN structure passes; mutating the 14th 'Z' or length always fails."""
    assert validate_gstin_structure(gstin.lower()) == gstin

    mutated_z = f"{gstin[:13]}{bad_z}{gstin[14]}"
    with pytest.raises(ValidationError):
        validate_gstin_structure(mutated_z)

    with pytest.raises(ValidationError):
        validate_gstin_structure(gstin[:-1])

    with pytest.raises(ValidationError):
        validate_gstin_structure(gstin + extra_char)
