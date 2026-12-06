"""Compliance limits, non-worsening semantics, integrity checks and gate fail-closed behaviour."""

from dataclasses import replace
from decimal import Decimal

import pytest

from factories import PRICES, UNIVERSE, cash_portfolio, moderate_policy, order, snapshot
from wealthpilot.compliance import GateConfig, PreTradeGate, Rule, RuleResult
from wealthpilot.compliance.limits import LIMIT_RULES
from wealthpilot.domain import MarketSnapshot, Order, PriceQuote, Side, Verdict

D = Decimal
GATE = PreTradeGate(UNIVERSE)
POLICY = moderate_policy()


def codes(d):
    return {r.rule for r in d.failures}


def ev(o, pf=None, snap=None, policy=POLICY, gate=GATE):
    return gate.evaluate(o, policy, pf or cash_portfolio(), snap or snapshot())


# ------------------------------------------------------------- hard limits


def test_no_short_selling():
    d = ev(order("BLUE", 11, Side.SELL), cash_portfolio(BLUE=10))
    assert "HARD_NO_SHORT" in codes(d)


def test_sell_without_holding_is_short():
    assert "HARD_NO_SHORT" in codes(ev(order("BLUE", 1, Side.SELL)))


def test_no_negative_cash():
    p = moderate_policy(max_order_weight=D("1"), max_position_weight=D("1"), max_sector_weight=D("1"),
                        min_cash_weight=D("0"), asset_class_limits={k: D("1") for k in POLICY.asset_class_limits})
    d = ev(order("GOVB", 2000), cash_portfolio(cash="100000.00"), policy=p)  # 200k > 100k cash
    assert "HARD_NO_NEGATIVE_CASH" in codes(d)


def test_fat_finger_order_size():
    # 140 * 150 = 21,000 = 21% of 100k NAV > 20% cap
    assert "HARD_ORDER_SIZE" in codes(ev(order("BLUE", 140)))


# --------------------------------------------------------- band limits


def test_position_cap_exactly_at_limit_is_allowed():
    # Fee pushes NAV slightly below 100k, so use a zero-fee gate to test the exact boundary.
    gate = PreTradeGate(UNIVERSE, GateConfig(fee_bps=D("0")))
    d = ev(order("GOVB", 100), gate=gate)  # 10,000 / 100,000 = exactly 10%
    assert d.approved, d.reasons


def test_position_cap_one_unit_over_is_rejected():
    gate = PreTradeGate(UNIVERSE, GateConfig(fee_bps=D("0")))
    assert "LIM_POSITION" in codes(ev(order("GOVB", 101), gate=gate))


def test_sector_cap():
    # technology cap 30%: hold BLUE 9.9% (66 units) ... use a policy with wider position cap
    p = moderate_policy(max_position_weight=D("0.5"), max_sector_weight=D("0.15"))
    pf = cash_portfolio(cash="90000.00", BLUE=66)  # tech = 9,900 / 99,900
    d = ev(order("SMALL", 1), pf, policy=replace(p))  # SMALL risk 4 unsuitable anyway
    d2 = ev(order("BLUE", 40), pf, policy=p)  # tech -> ~15.9% > 15%
    assert "LIM_SECTOR" in codes(d2)
    assert not d.approved


def test_asset_class_cap():
    p = moderate_policy(asset_class_limits={**POLICY.asset_class_limits, "commodity": D("0.05")})
    assert "LIM_ASSET_CLASS" in codes(ev(order("GOLD", 30), policy=p))  # 5.7% > 5%


def test_min_cash_floor():
    pf = cash_portfolio(cash="2500.00", GOVB=600, CORPB=0)  # cash 2500 / 62,500 = 4%
    p = moderate_policy(min_cash_weight=D("0.03"), max_position_weight=D("1"), max_sector_weight=D("1"),
                        asset_class_limits={**POLICY.asset_class_limits, "bond": D("1")})
    assert "LIM_MIN_CASH" in codes(ev(order("GOVB", 10), pf, policy=p))  # cash -> 1,499.5 ~2.4%
    assert ev(order("GOVB", 5), pf, policy=p).approved  # cash -> ~3.2%


# -------------------------------------------- non-worsening (passive breach)


def drifted():
    """BLUE was bought at 10% and then rallied: now ~18% of NAV (passive breach)."""
    prices = {**PRICES, "BLUE": D("300.00")}
    return cash_portfolio(cash="90000.00", BLUE=66), snapshot(prices=prices)


def test_selling_reduces_passive_breach_is_allowed_even_if_still_over():
    pf, snap = drifted()
    d = ev(order("BLUE", 10, Side.SELL), pf, snap)
    assert d.approved, d.reasons


def test_buying_more_of_breached_position_rejected():
    pf, snap = drifted()
    assert "LIM_POSITION" in codes(ev(order("BLUE", 1), pf, snap))


def test_unrelated_buy_with_fee_cannot_worsen_existing_breach():
    """With fees, buying anything shrinks NAV a little, raising the breached weight -> rejected."""
    pf, snap = drifted()
    assert "LIM_POSITION" in codes(ev(order("GOVB", 10), pf, snap))


# ------------------------------------------------------------- integrity


@pytest.mark.parametrize(
    "bad, rule",
    [
        (Order("O", "C001", "BLUE", Side.BUY, 0), "INT_WELL_FORMED"),
        (Order("O", "C001", "BLUE", Side.BUY, -5), "INT_WELL_FORMED"),
        (Order("O", "C001", "BLUE", Side.BUY, 1.5), "INT_WELL_FORMED"),
        (Order("O", "C001", "BLUE", Side.BUY, True), "INT_WELL_FORMED"),
        (Order("O", "C001", "BLUE", Side.BUY, 10**12), "INT_WELL_FORMED"),
        (Order("O", "C001", "BLUE", "buy", 1), "INT_WELL_FORMED"),
        (Order("", "C001", "BLUE", Side.BUY, 1), "INT_WELL_FORMED"),
        (Order("O", "C999", "BLUE", Side.BUY, 1), "INT_CLIENT_MATCH"),
        (Order("O", "C001", "NOPE", Side.BUY, 1), "INT_KNOWN_INSTRUMENT"),
    ],
)
def test_malformed_orders_rejected(bad, rule):
    d = ev(bad)
    assert d.verdict is Verdict.REJECTED and d.approval is None
    assert rule in codes(d)


def test_suspended_client():
    assert "INT_NOT_SUSPENDED" in codes(ev(order(), policy=moderate_policy(trading_suspended=True)))


@pytest.mark.parametrize("price", [D("0"), D("-1"), D("NaN"), D("Infinity")])
def test_bad_prices(price):
    snap = MarketSnapshot(0, {**snapshot().quotes, "BLUE": PriceQuote(price, 0)})
    assert "INT_PRICE" in codes(ev(order(), snap=snap))


def test_stale_and_future_prices():
    stale = MarketSnapshot(5, {**snapshot(5).quotes, "BLUE": PriceQuote(D("150"), 3)})
    future = MarketSnapshot(5, {**snapshot(5).quotes, "BLUE": PriceQuote(D("150"), 6)})
    assert "INT_PRICE" in codes(ev(order(), snap=stale))
    assert "INT_PRICE" in codes(ev(order(), snap=future))


def test_missing_price_for_a_held_position_fails_closed():
    quotes = dict(snapshot().quotes)
    del quotes["BANK"]
    d = ev(order("BLUE", 1), cash_portfolio(BANK=10), MarketSnapshot(0, quotes))
    assert "VALUATION" in codes(d)


# ----------------------------------------------------- fail-closed gate


class ExplodingRule(Rule):
    code = "BOOM"

    def evaluate(self, ctx):
        raise RuntimeError("bug in rule")


class GarbageRule(Rule):
    code = "GARBAGE"

    def evaluate(self, ctx):
        return "yes"  # not a RuleResult


class TruthyRule(Rule):
    code = "TRUTHY"

    def evaluate(self, ctx):
        return RuleResult(self.code, 1, "passed=1 is not passed=True")  # type: ignore[arg-type]


@pytest.mark.parametrize("bad_rule, code", [(ExplodingRule(), "ERROR_BOOM"), (GarbageRule(), "GARBAGE"),
                                            (TruthyRule(), "TRUTHY")])
def test_broken_rule_causes_rejection_not_approval(bad_rule, code):
    gate = PreTradeGate(UNIVERSE, limit_rules=(*LIMIT_RULES, bad_rule))
    d = ev(order(), gate=gate)
    assert d.verdict is Verdict.REJECTED and d.approval is None
    assert code in codes(d)


def test_empty_rule_set_still_requires_integrity():
    gate = PreTradeGate(UNIVERSE, suitability_rules=(), limit_rules=())
    assert not ev(order("NOPE", 1), gate=gate).approved


def test_approval_token_bound_to_gate_order_and_state():
    d = ev(order("BLUE", 10))
    pf, snap = cash_portfolio(), snapshot()
    assert d.approved and GATE.verify(d, pf, POLICY, snap)
    # different gate instance (different secret) cannot verify it
    assert not PreTradeGate(UNIVERSE).verify(d, pf, POLICY, snap)
    # portfolio changed since approval
    assert not GATE.verify(d, cash_portfolio(cash="99999.00"), POLICY, snap)
    # price of the traded symbol changed since approval
    moved = snapshot(prices={**PRICES, "BLUE": D("151.00")})
    assert not GATE.verify(d, pf, POLICY, moved)
    # order tampered after approval
    assert not GATE.verify(replace(d, order=replace(d.order, quantity=1000)), pf, POLICY, snap)
    # forged verdict without a token
    assert not GATE.verify(replace(d, approval=None), pf, POLICY, snap)
