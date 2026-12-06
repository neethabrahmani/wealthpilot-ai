"""Property tests for the strategy layer (Hypothesis, derandomised).

For ANY plausible policy, holdings and prices:
* targets are suitable, within buffered caps, leave the cash floor, and sum to <= 1;
* planned orders only use fresh quotes, never sell more than held, never propose an
  unsuitable buy, never spend cash below the floor, and respect the order-size cap;
* planning is deterministic.
"""

from decimal import Decimal

from hypothesis import given, strategies as st

from wealthpilot.compliance.invariants import suitability_violations
from wealthpilot.compliance.projection import Holdings, exposures
from wealthpilot.domain import MarketSnapshot, PriceQuote, Side
from wealthpilot.portfolio.allocation import target_weights
from wealthpilot.portfolio.rebalance import plan_orders
from wealthpilot.portfolio.risk import RiskModel

from factories import UNIVERSE
from sim_helpers import assert_targets_valid, default_strategy
from strategies import mostly_cash_portfolios, price_maps, realistic_policies

CFG = default_strategy()


@given(policy=realistic_policies(), scale=st.floats(0.1, 1.0))
def test_targets_always_valid(policy, scale):
    t = target_weights(policy, UNIVERSE, RiskModel(UNIVERSE, CFG.risk), CFG, scale)
    assert_targets_valid(policy, UNIVERSE, t, CFG)
    assert all(w > 0 for w in t.values())


@given(policy=realistic_policies(), pf=mostly_cash_portfolios(), prices=price_maps(),
       stale=st.sets(st.sampled_from(sorted(UNIVERSE)), max_size=3),
       flagged=st.booleans())
def test_planned_orders_are_sane(policy, pf, prices, stale, flagged):
    day = 10
    snap = MarketSnapshot(day, {s: PriceQuote(p, day - 2 if s in stale else day) for s, p in prices.items()})
    exp = exposures(Holdings(pf.cash, pf.positions), snap, UNIVERSE, 0)
    targets = target_weights(policy, UNIVERSE, RiskModel(UNIVERSE, CFG.risk), CFG)
    flags = {"min cash": 0.01} if flagged else {}
    plan = plan_orders(pf.client_id, day, pf, exp, targets, policy, snap, UNIVERSE, CFG, flags=flags,
                       allow_buys=not flagged)
    again = plan_orders(pf.client_id, day, pf, exp, targets, policy, snap, UNIVERSE, CFG, flags=flags,
                        allow_buys=not flagged)
    assert plan == again
    ids = [o.order_id for o in plan.orders]
    assert len(ids) == len(set(ids))
    max_order = Decimal(str(CFG.order_size_buffer)) * policy.max_order_weight * exp.nav
    spent = Decimal(0)
    proceeds = Decimal(0)
    for o in plan.orders:
        assert o.client_id == pf.client_id and o.quantity > 0
        assert o.symbol not in stale  # only fresh quotes are ever traded
        price = prices[o.symbol]
        if o.side is Side.SELL:
            assert o.quantity <= pf.quantity(o.symbol)
            proceeds += price * o.quantity
            if plan.reasons[o.order_id] != "exit":
                assert price * o.quantity <= max_order + price
        else:
            assert not flagged
            assert suitability_violations(o, policy, UNIVERSE) == []
            assert price * o.quantity <= max_order
            spent += price * o.quantity * Decimal("1.002")
    floor = (policy.min_cash_weight + Decimal(str(CFG.cash_buffer))) * exp.nav
    if spent:
        assert pf.cash + proceeds - spent >= floor - Decimal("0.01")
    if exp.stale or flagged:  # on such days only exits and corrective sells
        assert all(plan.reasons[o.order_id] in ("exit", "corrective") for o in plan.orders if o.side is Side.SELL)
