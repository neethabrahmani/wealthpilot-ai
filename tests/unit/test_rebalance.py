"""Rebalancing planner: corrective trims, breach-day behaviour, data gaps, cash and size limits."""

from decimal import Decimal

from wealthpilot.compliance.projection import Holdings, exposures
from wealthpilot.domain import MarketSnapshot, PriceQuote, Side
from wealthpilot.portfolio.rebalance import corrective_caps, near_limit_flags, plan_orders

from factories import PRICES, UNIVERSE, cash_portfolio, moderate_policy, snapshot
from sim_helpers import default_strategy

D = Decimal


def _plan(pf, targets, policy=None, snap=None, flags=None, **kw):
    policy = policy or moderate_policy()
    snap = snap or snapshot()
    exp = exposures(Holdings(pf.cash, pf.positions), snap, UNIVERSE)
    return plan_orders(pf.client_id, snap.day, pf, exp, targets, policy, snap, UNIVERSE, default_strategy(),
                       flags=flags, **kw), exp


def test_buys_to_target_from_cash_and_respect_cash_floor():
    pf = cash_portfolio(cash="100000.00")
    plan, _ = _plan(pf, {"GOVB": 0.5, "BLUE": 0.09, "GOLD": 0.09})
    assert plan.orders and all(o.side is Side.BUY for o in plan.orders)
    spent = sum(PRICES[o.symbol] * o.quantity for o in plan.orders)
    assert spent * D("1.002") <= pf.cash * (1 - D("0.02") - D("0.01")) + D("0.01")
    for o in plan.orders:  # order-size cap with buffer
        assert PRICES[o.symbol] * o.quantity <= D("0.95") * D("0.20") * pf.cash + D("0.01")


def test_target_at_buffered_cap_still_trims_when_near_limit():
    """Regression (AI audit log): when the target already equalled 0.9 x cap, the corrective
    cap equalled the target, the trim was classified as an ordinary drift sell and then skipped
    as inside the drift band, so the position drifted into a breach and stayed there."""
    policy = moderate_policy()  # position cap 10%
    # BLUE 9.7% of NAV (above 0.95 x cap trigger, still below the cap)
    pf = cash_portfolio(cash=str(D("100000") - 65 * PRICES["BLUE"]), BLUE=65)
    plan, exp = _plan(pf, {"BLUE": 0.09}, policy, allow_buys=False)
    w = float(exp.position_weights["BLUE"])
    assert 0.095 < w < 0.10
    sells = [o for o in plan.orders if o.side is Side.SELL and o.symbol == "BLUE"]
    assert sells, "near-limit holding must be trimmed even if its target equals the buffered cap"
    assert plan.reasons[sells[0].order_id] == "corrective"


def test_on_breach_days_only_corrective_sells_are_proposed():
    policy = moderate_policy(max_position_weight=D("0.60"), max_sector_weight=D("0.80"))
    # GOLD breaches the 10% commodity limit; GOVB (50%) is far above its 20% target but compliant.
    # Selling GOVB would pay a fee, lower NAV and so RAISE the breached commodity weight: the gate
    # would reject it. Only the corrective GOLD sell may be proposed today.
    pf = cash_portfolio(cash="36700.00", GOLD=70, GOVB=500)
    snap = snapshot()
    from wealthpilot.compliance import measure_breaches
    flags = {k: float(v) for k, v in measure_breaches(pf, policy, snap, UNIVERSE).items()}
    assert list(flags) == ["asset class commodity"]
    plan, _ = _plan(pf, {"GOLD": 0.08, "GOVB": 0.2}, policy, snap, flags=flags, allow_buys=False)
    assert {o.symbol for o in plan.orders} == {"GOLD"}
    assert all(o.side is Side.SELL for o in plan.orders)


def test_no_fresh_quote_means_deferred_never_ordered():
    prices = dict(PRICES)
    snap = MarketSnapshot(5, {s: PriceQuote(p, 5 if s != "BLUE" else 2) for s, p in prices.items()})
    pf = cash_portfolio(cash="100000.00")
    plan, _ = _plan(pf, {"BLUE": 0.09, "GOVB": 0.3}, snap=snap)
    assert "BLUE" in plan.deferred
    assert all(o.symbol != "BLUE" for o in plan.orders)


def test_unsuitable_buys_are_never_proposed():
    pf = cash_portfolio(cash="100000.00")
    plan, _ = _plan(pf, {"TOBAC": 0.09, "LEV3X": 0.09, "GOVB": 0.3})  # excluded sector / complex
    assert {o.symbol for o in plan.orders} == {"GOVB"}


def test_exit_sells_whole_holding_and_never_more_than_held():
    pf = cash_portfolio(cash="90000.00", GOLD=10)
    plan, _ = _plan(pf, {"GOVB": 0.3})  # GOLD no longer targeted -> exit
    sell = [o for o in plan.orders if o.side is Side.SELL]
    assert len(sell) == 1 and sell[0].symbol == "GOLD" and sell[0].quantity == 10
    assert plan.reasons[sell[0].order_id] == "exit"


def test_buy_and_hold_mode_never_sells():
    pf = cash_portfolio(cash="10000.00", BLUE=500)  # massively overweight
    plan, _ = _plan(pf, {"BLUE": 0.09}, allow_sells=False)
    assert all(o.side is Side.BUY for o in plan.orders)


def test_corrective_caps_for_each_label_kind():
    policy = moderate_policy()
    current = {"BLUE": 0.12, "SMALL": 0.08, "GOVB": 0.5, "GOLD": 0.15}
    caps = corrective_caps({"position BLUE": 0.02, "sector technology": 0.0, "asset class commodity": 0.05,
                            "min cash": 0.01}, current, UNIVERSE, policy, 0.9)
    assert caps["BLUE"] <= 0.09 + 1e-12
    assert caps["BLUE"] + caps["SMALL"] <= 0.30 * 0.9 + 1e-12
    assert caps["GOLD"] <= 0.10 * 0.9 + 1e-12
    assert all(caps[s] <= current[s] for s in caps)


def test_near_limit_flags_use_trigger():
    policy = moderate_policy()
    pf = cash_portfolio(cash=str(D("100000") - 65 * PRICES["BLUE"]), BLUE=65)
    exp = exposures(Holdings(pf.cash, pf.positions), snapshot(), UNIVERSE)
    assert "position BLUE" in near_limit_flags(exp, policy, UNIVERSE, 0.95)
    assert "position BLUE" not in near_limit_flags(exp, policy, UNIVERSE, 0.99)


def test_small_corrective_sell_rounds_up_instead_of_to_zero():
    """Regression (AI audit log 19): a breach smaller than one unit's value produced qty 0 and
    stayed uncured for 35 days (seed 2024/99, C038, commodity limit 2%)."""
    policy = moderate_policy(asset_class_limits={**moderate_policy().asset_class_limits,
                                                 __import__("wealthpilot.domain", fromlist=["AssetClass"]).AssetClass.COMMODITY: D("0.02")})
    # GOLD 11 x 190 = 2,090 of 100,000 = 2.09% vs cap 2%: trim to 1.8% needs 290 = 1.5 units
    pf = cash_portfolio(cash=str(D("100000") - 11 * PRICES["GOLD"]), GOLD=11)
    from wealthpilot.compliance import measure_breaches
    flags = {k: float(v) for k, v in measure_breaches(pf, policy, snapshot(), UNIVERSE).items()}
    assert "asset class commodity" in flags
    plan, _ = _plan(pf, {"GOLD": 0.018}, policy, flags=flags, allow_buys=False)
    sells = [o for o in plan.orders if o.symbol == "GOLD"]
    assert sells and sells[0].quantity == 2  # ceil(1.53), not floor
