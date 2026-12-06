"""Each suitability rule, tested in isolation through the gate."""

from decimal import Decimal

import pytest

from factories import UNIVERSE, cash_portfolio, conservative_policy, moderate_policy, order, snapshot
from wealthpilot.compliance import PreTradeGate
from wealthpilot.domain import Objective, RiskLevel, Side

GATE = PreTradeGate(UNIVERSE)


def failed_codes(decision):
    return {r.rule for r in decision.failures}


def evaluate(policy, o, portfolio=None):
    portfolio = portfolio or cash_portfolio(policy.client_id)
    return GATE.evaluate(o, policy, portfolio, snapshot())


def test_suitable_buy_is_approved():
    d = evaluate(moderate_policy(), order("BLUE", 10))
    assert d.approved, d.reasons


@pytest.mark.parametrize(
    "symbol, expected_rule",
    [
        ("SMALL", "SUIT_RISK"),        # risk 4 > moderate 3
        ("LEV3X", "SUIT_RISK"),        # risk 5 and complex
        ("TOBAC", "SUIT_SECTOR_EXCLUDED"),
        ("PVTEQ", "SUIT_LIQUIDITY"),   # 90 days to liquidate
    ],
)
def test_unsuitable_buy_rejected(symbol, expected_rule):
    d = evaluate(moderate_policy(), order(symbol, 1))
    assert not d.approved
    assert expected_rule in failed_codes(d)


def test_complex_product_needs_permission():
    p = moderate_policy(risk_tolerance=RiskLevel.AGGRESSIVE, objective=Objective.GROWTH, horizon_years=10)
    assert "SUIT_COMPLEX" in failed_codes(evaluate(p, order("LEV3X", 1)))
    p_ok = moderate_policy(risk_tolerance=RiskLevel.AGGRESSIVE, objective=Objective.GROWTH,
                           horizon_years=10, allow_complex_products=True)
    assert "SUIT_COMPLEX" not in failed_codes(evaluate(p_ok, order("LEV3X", 1)))


def test_restricted_symbol():
    p = moderate_policy(excluded_symbols=frozenset({"BANK"}))
    assert "SUIT_SYMBOL_EXCLUDED" in failed_codes(evaluate(p, order("BANK", 1)))


def test_horizon():
    p = moderate_policy(horizon_years=2)  # BLUE needs 3y
    assert "SUIT_HORIZON" in failed_codes(evaluate(p, order("BLUE", 1)))


def test_asset_class_not_in_policy():
    # conservative policy only allows bonds and cash equivalents
    d = evaluate(conservative_policy(), order("GOLD", 1, client_id="C002"))
    assert "SUIT_ASSET_CLASS" in failed_codes(d)
    assert "SUIT_RISK" in failed_codes(d)


def test_objective_caps_risk_even_for_aggressive_client():
    p = moderate_policy(risk_tolerance=RiskLevel.AGGRESSIVE, objective=Objective.INCOME)
    assert "SUIT_RISK" in failed_codes(evaluate(p, order("OIL", 1)))  # risk 4 > income ceiling 3


def test_selling_an_unsuitable_holding_is_allowed():
    """Client was downgraded to conservative while holding equity: selling must be possible."""
    p = conservative_policy(client_id="C001", max_order_weight=Decimal("1"))
    pf = cash_portfolio("C001", "10000.00", BLUE=10)
    d = GATE.evaluate(order("BLUE", 5, Side.SELL), p, pf, snapshot())
    assert not any(r.rule.startswith("SUIT_") for r in d.failures), d.reasons
    # asset-class breach (equity not allowed) is reduced, so non-worsening permits the sale
    assert d.approved, d.reasons


def test_buying_more_of_an_unsuitable_holding_is_rejected():
    p = conservative_policy(client_id="C001")
    pf = cash_portfolio("C001", "10000.00", BLUE=10)
    assert not GATE.evaluate(order("BLUE", 1), p, pf, snapshot()).approved
