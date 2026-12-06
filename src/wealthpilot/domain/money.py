"""Exact money arithmetic.

All amounts are ``decimal.Decimal``. Binary floats are refused on purpose:
``0.1 + 0.2 != 0.3`` in float, and a ledger that drifts by fractions of a cent
cannot be reconciled exactly by the invariant checker.
"""

from __future__ import annotations

from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation

CENT = Decimal("0.01")
ZERO = Decimal("0")
ONE = Decimal("1")
BPS = Decimal("10000")


def to_decimal(value: object) -> Decimal:
    """Convert int / str / Decimal to Decimal. Floats and bools are rejected."""
    if isinstance(value, bool) or isinstance(value, float):
        raise TypeError(f"refusing inexact numeric type {type(value).__name__}: {value!r}")
    if isinstance(value, Decimal):
        result = value
    elif isinstance(value, (int, str)):
        try:
            result = Decimal(value)
        except InvalidOperation as exc:
            raise ValueError(f"not a number: {value!r}") from exc
    else:
        raise TypeError(f"unsupported numeric type {type(value).__name__}")
    if not result.is_finite():
        raise ValueError(f"non-finite number: {value!r}")
    return result


def to_money(value: object) -> Decimal:
    """Round to cents with banker's rounding."""
    return to_decimal(value).quantize(CENT, rounding=ROUND_HALF_EVEN)


def fee_for(notional: Decimal, fee_bps: Decimal) -> Decimal:
    """Commission for a trade, in cents."""
    return to_money(notional * fee_bps / BPS)
