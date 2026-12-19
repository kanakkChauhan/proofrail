"""Pure validators for Indian business identifiers (D-007).

Security invariant: error messages and details must never include raw account
numbers, GSTINs, PANs, or IFSCs; only field names, lengths, and reason codes.
"""

import re

from app.domain.errors import ValidationError

# UNVERIFIED: provisional GST state/UT code set (01-38, 97, 99).
# Owner will verify against an authoritative GSTN source in M3 (see D-007).
UNVERIFIED_GST_STATE_CODES: frozenset[str] = frozenset(
    {f"{code:02d}" for code in range(1, 39)} | {"97", "99"}
)

_PAN_RE = re.compile(r"^[A-Z]{5}[0-9]{4}[A-Z]$")
_IFSC_RE = re.compile(r"^[A-Z]{4}0[A-Z0-9]{6}$")
_GSTIN_STRUCTURE_RE = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")


def validate_pan(raw: str) -> str:
    """Validate PAN format (^[A-Z]{5}[0-9]{4}[A-Z]$) and return normalized uppercase."""
    normalized = raw.strip().upper()
    if not _PAN_RE.fullmatch(normalized):
        raise ValidationError(
            "Invalid PAN format",
            details={
                "field": "pan",
                "reason": "invalid_format",
                "length": len(normalized),
            },
        )
    return normalized


def validate_ifsc(raw: str) -> str:
    """Validate IFSC format (^[A-Z]{4}0[A-Z0-9]{6}$) and return normalized uppercase."""
    normalized = raw.strip().upper()
    if not _IFSC_RE.fullmatch(normalized):
        raise ValidationError(
            "Invalid IFSC format",
            details={
                "field": "ifsc",
                "reason": "invalid_format",
                "length": len(normalized),
            },
        )
    return normalized


def validate_gstin_structure(raw: str) -> str:
    """Validate 15-char GSTIN structure only (check-character algorithm deferred to M3).

    Checks:
    - Exact length 15 after strip/uppercase
    - Leading 2-digit state code in UNVERIFIED_GST_STATE_CODES
    - 10-char PAN block, entity char [1-9A-Z], 14th char 'Z', 15th char [0-9A-Z]
    """
    normalized = raw.strip().upper()
    if len(normalized) != 15:
        raise ValidationError(
            "Invalid GSTIN length",
            details={
                "field": "gstin",
                "reason": "invalid_length",
                "length": len(normalized),
            },
        )
    if normalized[13] != "Z":
        raise ValidationError(
            "Invalid GSTIN 14th character (expected Z)",
            details={
                "field": "gstin",
                "reason": "invalid_z_marker",
                "length": 15,
            },
        )
    if normalized[:2] not in UNVERIFIED_GST_STATE_CODES:
        raise ValidationError(
            "Invalid GSTIN state code",
            details={
                "field": "gstin",
                "reason": "invalid_state_code",
                "length": 15,
            },
        )
    if not _GSTIN_STRUCTURE_RE.fullmatch(normalized):
        raise ValidationError(
            "Invalid GSTIN structure",
            details={
                "field": "gstin",
                "reason": "invalid_structure",
                "length": 15,
            },
        )
    return normalized


def validate_bank_account_number(
    raw: str,
    *,
    min_len: int = 9,
    max_len: int = 18,
) -> str:
    """Validate digits-only bank account number within [min_len, max_len].

    Defaults (9..18) are owner defaults per D-007; callers may pass policy bounds.
    """
    if isinstance(min_len, bool) or isinstance(max_len, bool) or min_len < 1 or max_len < min_len:
        raise ValidationError(
            "Invalid bank account length bounds",
            details={"field": "bank_account_number", "reason": "invalid_bounds"},
        )
    normalized = raw.strip()
    if not normalized.isascii() or not normalized.isdigit():
        raise ValidationError(
            "Bank account number must contain ASCII digits only",
            details={
                "field": "bank_account_number",
                "reason": "non_digit_characters",
                "length": len(normalized),
            },
        )
    if not (min_len <= len(normalized) <= max_len):
        raise ValidationError(
            "Bank account number length out of allowed range",
            details={
                "field": "bank_account_number",
                "reason": "length_out_of_range",
                "length": len(normalized),
                "min_len": min_len,
                "max_len": max_len,
            },
        )
    return normalized


_GSTIN_ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
_GSTIN_BASE = 36


def gstin_check_char(first_fourteen: str) -> str:
    """Return the check character for the first 14 GSTIN characters (base-36 Luhn)."""
    if len(first_fourteen) != 14 or any(c not in _GSTIN_ALPHABET for c in first_fourteen):
        raise ValidationError(
            "Invalid GSTIN prefix",
            details={
                "field": "gstin",
                "reason": "invalid_prefix",
                "length": len(first_fourteen),
            },
        )
    total = 0
    for index, char in enumerate(first_fourteen):
        product = _GSTIN_ALPHABET.index(char) * (2 if index % 2 else 1)
        total += product // _GSTIN_BASE + product % _GSTIN_BASE
    return _GSTIN_ALPHABET[(_GSTIN_BASE - total % _GSTIN_BASE) % _GSTIN_BASE]


def validate_gstin(raw: str) -> str:
    """Validate GSTIN structure and check character; return the normalized value."""
    normalized = validate_gstin_structure(raw)
    if gstin_check_char(normalized[:14]) != normalized[14]:
        raise ValidationError(
            "Invalid GSTIN check character",
            details={"field": "gstin", "reason": "bad_checksum", "length": 15},
        )
    return normalized
