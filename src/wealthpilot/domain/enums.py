"""Enumerations shared across the system."""

from __future__ import annotations

from enum import Enum, IntEnum


class RiskLevel(IntEnum):
    """Risk on a 1-5 scale.

    Used for both a client's risk *tolerance* and a product's risk *rating*,
    so the two can be compared directly: a client may only buy products whose
    rating is <= their tolerance.
    """

    CONSERVATIVE = 1
    MODERATELY_CONSERVATIVE = 2
    MODERATE = 3
    MODERATELY_AGGRESSIVE = 4
    AGGRESSIVE = 5


class Objective(str, Enum):
    """Client investment objective. Each objective carries a risk ceiling."""

    CAPITAL_PRESERVATION = "capital_preservation"
    INCOME = "income"
    BALANCED = "balanced"
    GROWTH = "growth"
    AGGRESSIVE_GROWTH = "aggressive_growth"

    @property
    def max_product_risk(self) -> RiskLevel:
        """Highest product risk rating consistent with this objective."""
        return _OBJECTIVE_RISK_CEILING[self]


_OBJECTIVE_RISK_CEILING: dict[Objective, RiskLevel] = {
    Objective.CAPITAL_PRESERVATION: RiskLevel.MODERATELY_CONSERVATIVE,
    Objective.INCOME: RiskLevel.MODERATE,
    Objective.BALANCED: RiskLevel.MODERATELY_AGGRESSIVE,
    Objective.GROWTH: RiskLevel.AGGRESSIVE,
    Objective.AGGRESSIVE_GROWTH: RiskLevel.AGGRESSIVE,
}


class AssetClass(str, Enum):
    EQUITY = "equity"
    BOND = "bond"
    CASH_EQUIVALENT = "cash_equivalent"
    COMMODITY = "commodity"
    REAL_ESTATE = "real_estate"
    ALTERNATIVE = "alternative"


class Side(str, Enum):
    BUY = "buy"
    SELL = "sell"


class Verdict(str, Enum):
    APPROVED = "approved"
    REJECTED = "rejected"


class ExecutionStatus(str, Enum):
    FILLED = "filled"
    REJECTED = "rejected"
    HALTED = "halted"  # an invariant violation was detected; nothing committed
