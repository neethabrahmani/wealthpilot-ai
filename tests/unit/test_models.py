from decimal import Decimal

import pytest

from factories import UNIVERSE, conservative_policy, moderate_policy
from wealthpilot.domain import AssetClass, Instrument, Objective, Portfolio, RiskLevel
from wealthpilot.domain.money import fee_for, to_decimal, to_money


class TestMoney:
    def test_rejects_float(self):
        with pytest.raises(TypeError):
            to_decimal(0.1)

    def test_rejects_bool(self):
        with pytest.raises(TypeError):
            to_decimal(True)

    @pytest.mark.parametrize("bad", ["NaN", "Infinity", "-Infinity", "abc", ""])
    def test_rejects_non_finite_or_garbage(self, bad):
        with pytest.raises(ValueError):
            to_decimal(bad)

    def test_bankers_rounding(self):
        assert to_money("0.125") == Decimal("0.12")
        assert to_money("0.135") == Decimal("0.14")

    def test_fee(self):
        assert fee_for(Decimal("10000"), Decimal("5")) == Decimal("5.00")


class TestPortfolio:
    def test_negative_cash_rejected(self):
        with pytest.raises(ValueError):
            Portfolio("C1", Decimal("-0.01"))

    def test_short_position_rejected(self):
        with pytest.raises(ValueError):
            Portfolio("C1", Decimal("10"), {"BLUE": -1})

    def test_float_quantity_rejected(self):
        with pytest.raises(TypeError):
            Portfolio("C1", Decimal("10"), {"BLUE": 1.5})

    def test_zero_positions_dropped_and_immutable(self):
        p = Portfolio("C1", Decimal("10"), {"BLUE": 0, "BANK": 3})
        assert dict(p.positions) == {"BANK": 3}
        with pytest.raises(TypeError):
            p.positions["BANK"] = 99  # type: ignore[index]
        with pytest.raises(AttributeError):
            p.cash = Decimal("1")  # type: ignore[misc]


class TestPolicy:
    def test_weights_must_be_fractions(self):
        with pytest.raises(ValueError):
            moderate_policy(max_position_weight=Decimal("1.5"))
        with pytest.raises(ValueError):
            moderate_policy(min_cash_weight=Decimal("-0.1"))

    def test_float_weight_rejected(self):
        with pytest.raises(TypeError):
            moderate_policy(max_position_weight=0.1)

    def test_effective_risk_is_stricter_of_tolerance_and_objective(self):
        aggressive_but_preserving = moderate_policy(
            risk_tolerance=RiskLevel.AGGRESSIVE, objective=Objective.CAPITAL_PRESERVATION
        )
        assert aggressive_but_preserving.effective_max_product_risk == RiskLevel.MODERATELY_CONSERVATIVE
        assert conservative_policy().effective_max_product_risk == RiskLevel.CONSERVATIVE

    def test_limits_are_read_only(self):
        p = moderate_policy()
        with pytest.raises(TypeError):
            p.asset_class_limits[AssetClass.EQUITY] = Decimal("1")  # type: ignore[index]


class TestInstrument:
    def test_invalid_symbol(self):
        with pytest.raises(ValueError):
            Instrument("bad symbol", AssetClass.EQUITY, "tech", RiskLevel.MODERATE)

    def test_invalid_risk(self):
        with pytest.raises(ValueError):
            Instrument("XYZ", AssetClass.EQUITY, "tech", 9)  # type: ignore[arg-type]

    def test_universe_fixture_valid(self):
        assert len(UNIVERSE) == 12
