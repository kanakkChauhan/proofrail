"""Integer-paise Money value object with Indian digit grouping (D-007)."""

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from app.domain.errors import ValidationError

_BPS_DENOMINATOR = Decimal(10_000)
_PAISE_PER_RUPEE = Decimal(100)
_ONE = Decimal(1)


def _require_int(value: object, *, field: str) -> int:
    """Validate that value is a true int (rejecting bool and float)."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(
            f"{field} must be an integer",
            details={"field": field, "reason": "expected_int"},
        )
    return value


def _validate_currency(currency: object) -> str:
    """Validate that currency is a 3-letter uppercase ASCII ISO code."""
    if (
        not isinstance(currency, str)
        or len(currency) != 3
        or not currency.isascii()
        or not currency.isalpha()
        or currency != currency.upper()
    ):
        raise ValidationError(
            "Currency must be a 3-letter uppercase ASCII code",
            details={"field": "currency", "reason": "invalid_currency"},
        )
    return currency


@dataclass(frozen=True)
class Money:
    """Immutable monetary amount stored in integer minor units (paise for INR).

    Invariants:
    - amount_paise is a true int (negatives allowed; bool and float rejected).
    - currency is a 3-letter uppercase ASCII code.
    - Cross-currency arithmetic and ordering raise ValidationError.
    """

    amount_paise: int
    currency: str = "INR"

    def __post_init__(self) -> None:
        _require_int(self.amount_paise, field="amount_paise")
        _validate_currency(self.currency)

    @classmethod
    def from_rupees(cls, value: int | str | Decimal, currency: str = "INR") -> "Money":
        """Parse major units into integer minor units using Decimal ROUND_HALF_UP."""
        _validate_currency(currency)
        if isinstance(value, bool) or isinstance(value, float):
            raise ValidationError(
                "Monetary value cannot be bool or float",
                details={"field": "value", "reason": "float_or_bool_forbidden"},
            )
        if isinstance(value, int):
            dec = Decimal(value)
        elif isinstance(value, Decimal):
            dec = value
        elif isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                raise ValidationError(
                    "Monetary string cannot be empty",
                    details={"field": "value", "reason": "empty_string"},
                )
            try:
                dec = Decimal(stripped)
            except InvalidOperation as exc:
                raise ValidationError(
                    "Invalid decimal monetary string",
                    details={"field": "value", "reason": "invalid_decimal"},
                ) from exc
        else:
            raise ValidationError(
                "Unsupported monetary input type",
                details={"field": "value", "reason": "unsupported_type"},
            )

        if not dec.is_finite():
            raise ValidationError(
                "Monetary value must be finite",
                details={"field": "value", "reason": "non_finite"},
            )
        paise = int((dec * _PAISE_PER_RUPEE).quantize(_ONE, rounding=ROUND_HALF_UP))
        return cls(amount_paise=paise, currency=currency)

    def _check_same_currency(self, other: "Money") -> None:
        if not isinstance(other, Money):
            raise ValidationError(
                "Operand must be Money",
                details={"reason": "expected_money"},
            )
        if self.currency != other.currency:
            raise ValidationError(
                "Currency mismatch",
                details={"reason": "currency_mismatch"},
            )

    def __add__(self, other: "Money") -> "Money":
        self._check_same_currency(other)
        return Money(amount_paise=self.amount_paise + other.amount_paise, currency=self.currency)

    def __sub__(self, other: "Money") -> "Money":
        self._check_same_currency(other)
        return Money(amount_paise=self.amount_paise - other.amount_paise, currency=self.currency)

    def __neg__(self) -> "Money":
        return Money(amount_paise=-self.amount_paise, currency=self.currency)

    def __abs__(self) -> "Money":
        return Money(amount_paise=abs(self.amount_paise), currency=self.currency)

    def __lt__(self, other: "Money") -> bool:
        self._check_same_currency(other)
        return self.amount_paise < other.amount_paise

    def __le__(self, other: "Money") -> bool:
        self._check_same_currency(other)
        return self.amount_paise <= other.amount_paise

    def __gt__(self, other: "Money") -> bool:
        self._check_same_currency(other)
        return self.amount_paise > other.amount_paise

    def __ge__(self, other: "Money") -> bool:
        self._check_same_currency(other)
        return self.amount_paise >= other.amount_paise

    def apply_bps(self, rate_bp: int) -> "Money":
        """Compute amount * (rate_bp / 10_000) via Decimal ROUND_HALF_UP (no floats)."""
        bp = _require_int(rate_bp, field="rate_bp")
        raw = (Decimal(self.amount_paise) * Decimal(bp)) / _BPS_DENOMINATOR
        rounded = int(raw.quantize(_ONE, rounding=ROUND_HALF_UP))
        return Money(amount_paise=rounded, currency=self.currency)

    def format_inr(self, *, symbol: bool = True) -> str:
        """Format an INR amount with Indian digit grouping (e.g. ₹12,34,567.89)."""
        if self.currency != "INR":
            raise ValidationError(
                "format_inr requires INR currency",
                details={"field": "currency", "reason": "expected_inr"},
            )
        sign = "-" if self.amount_paise < 0 else ""
        rupees, paise = divmod(abs(self.amount_paise), 100)
        rupees_str = str(rupees)
        if len(rupees_str) <= 3:
            grouped = rupees_str
        else:
            last_three = rupees_str[-3:]
            rest = rupees_str[:-3]
            groups: list[str] = []
            while len(rest) > 2:
                groups.append(rest[-2:])
                rest = rest[:-2]
            if rest:
                groups.append(rest)
            groups.reverse()
            grouped = ",".join([*groups, last_three])
        prefix = "₹" if symbol else ""
        return f"{sign}{prefix}{grouped}.{paise:02d}"
