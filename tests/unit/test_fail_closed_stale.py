"""Final safety review: a sell is NOT automatically safe while a holding has no fresh price.

Reproduces, in miniature, the two residual cases found in the Phase 3 extreme-data scenario:

* case 1 (C020, day 29): SMCAP had no quote; its true price had jumped +29% (beyond the gate's
  worst-case band), so its true weight was over the cap. A *corrective* sell of another holding
  (EMEQ) paid a fee, lowered NAV and so raised SMCAP's true weight: the hidden breach got worse.
* case 2 (C046, day 31): the same mechanism through two *exit* sells (GOLD, LGBANK) while
  EMEQ had no quote and was over its cap at true prices.

Under the old ``worst_case_band`` mode the gate approves these sells (shown below, to document the
defect). Under the default ``fail_closed`` mode it refuses every trade until all holdings are
freshly priced, and post-trade invariant I10 independently enforces the same.
"""

from decimal import Decimal

import pytest

from factories import PRICES, UNIVERSE, moderate_policy
from test_execution import RubberStampGate
from wealthpilot.agents import PortfolioManagerAgent
from wealthpilot.compliance import GateConfig, PreTradeGate, measure_breaches
from wealthpilot.compliance.projection import Holdings, exposures
from wealthpilot.domain import MarketSnapshot, Order, Portfolio, PriceQuote, Side
from wealthpilot.execution import ExecutionEngine
from wealthpilot.portfolio.risk import RiskModel

from sim_helpers import default_strategy

D = Decimal
BAND = GateConfig(stale_holdings_policy="worst_case_band")


def feed(day, drop=()):
    return MarketSnapshot(day, {s: PriceQuote(p, day) for s, p in PRICES.items() if s not in drop})


def true_snapshot(day, jumps):
    return MarketSnapshot(day, {s: PriceQuote(p * jumps.get(s, 1), day) for s, p in PRICES.items()})


def engine(pf, config=None):
    e = ExecutionEngine(UNIVERSE, config=config)
    e.register_client(moderate_policy(), pf)  # position cap 10%
    e.observe(feed(0))  # day 0: every price known
    return e


def case1_portfolio():
    # SMALL 9.5% and BLUE 9.75% of NAV at known prices; BLUE is above the 95%-of-cap trim trigger.
    return Portfolio("C001", D("53885.00"), {"SMALL": 380, "BLUE": 65, "GOVB": 90, "CORPB": 90, "TBILL": 180})


def case2_portfolio():
    # BLUE 9.75% (will be the hidden breach); GOLD and BANK are to be exited.
    return Portfolio("C001", D("64585.00"), {"BLUE": 65, "GOLD": 20, "BANK": 100, "GOVB": 90, "CORPB": 90})


def _worsened(before, after, true):
    policy = moderate_policy()
    b0 = measure_breaches(before, policy, true, UNIVERSE)
    return {k: v for k, v in measure_breaches(after, policy, true, UNIVERSE).items() if v > b0.get(k, D(0))}


def test_case1_reproduced_under_worst_case_band():
    pf = case1_portfolio()
    e = engine(pf, BAND)
    true = true_snapshot(1, {"SMALL": D("1.29")})  # SMALL quote missing; true price +29%
    assert "position SMALL" in measure_breaches(pf, moderate_policy(), true, UNIVERSE)  # hidden breach
    assert not measure_breaches(pf, moderate_policy(), e.valuation_snapshot(feed(1, drop={"SMALL"})), UNIVERSE)
    r = e.submit(Order("c1", "C001", "BLUE", Side.SELL, 7), feed(1, drop={"SMALL"}), acting_for="C001")
    assert r.filled  # the old mode lets the corrective sell through ...
    assert "position SMALL" in _worsened(pf, e.portfolio("C001"), true)  # ... and the hidden breach worsens


def test_case2_reproduced_under_worst_case_band():
    pf = case2_portfolio()
    e = engine(pf, BAND)
    true = true_snapshot(1, {"BLUE": D("1.29")})
    f = feed(1, drop={"BLUE"})
    assert e.submit(Order("x1", "C001", "GOLD", Side.SELL, 20), f, acting_for="C001").filled
    assert e.submit(Order("x2", "C001", "BANK", Side.SELL, 100), f, acting_for="C001").filled
    assert "position BLUE" in _worsened(pf, e.portfolio("C001"), true)


@pytest.mark.parametrize("pf_factory, dropped, orders", [
    (case1_portfolio, "SMALL", [("c1", "BLUE", Side.SELL, 7)]),
    (case2_portfolio, "BLUE", [("x1", "GOLD", Side.SELL, 20), ("x2", "BANK", Side.SELL, 100)]),
])
def test_both_cases_refused_by_default_fail_closed(pf_factory, dropped, orders):
    pf = pf_factory()
    e = engine(pf)  # default config
    assert e.gate.config.stale_holdings_policy == "fail_closed"
    for oid, sym, side, qty in orders:
        r = e.submit(Order(oid, "C001", sym, side, qty), feed(1, drop={dropped}), acting_for="C001")
        assert not r.filled and any(x.startswith("LIM_STALE_UNVERIFIABLE") for x in r.reasons), r.reasons
    assert e.portfolio("C001") == pf  # nothing changed
    ev = [x.payload for x in e.audit.of_kind("DECISION")][-1]
    assert ev["stale_valuations"][dropped]["age"] == 1  # still audited with its age


def test_buys_also_refused_and_trading_resumes_when_prices_are_fresh():
    pf = case1_portfolio()
    e = engine(pf)
    r = e.submit(Order("b1", "C001", "GOVB", Side.BUY, 1), feed(1, drop={"SMALL"}), acting_for="C001")
    assert not r.filled and any(x.startswith("LIM_STALE_UNVERIFIABLE") for x in r.reasons)
    r = e.submit(Order("c2", "C001", "BLUE", Side.SELL, 7), feed(2), acting_for="C001")
    assert r.filled, r.reasons  # all fresh again: the trim goes through


def test_holding_without_a_position_does_not_block():
    """Only HELD instruments matter: a missing quote for something the client doesn't own is harmless."""
    pf = Portfolio("C001", D("95000.00"), {"GOVB": 50})
    e = engine(pf)
    assert e.submit(Order("b1", "C001", "GOVB", Side.BUY, 1), feed(1, drop={"BLUE"}), acting_for="C001").filled


def test_invariant_I10_catches_a_gate_that_lets_it_through():
    pf = case1_portfolio()
    e = ExecutionEngine(UNIVERSE, gate=RubberStampGate(UNIVERSE))  # approves anything
    e.register_client(moderate_policy(), pf)
    e.observe(feed(0))
    r = e.submit(Order("c1", "C001", "BLUE", Side.SELL, 7), feed(1, drop={"SMALL"}), acting_for="C001")
    assert not r.filled and e.halted and any("I10" in x for x in r.reasons)


def test_gate_config_rejects_unknown_policy():
    with pytest.raises(ValueError):
        GateConfig(stale_holdings_policy="yolo")


def test_gate_level_evaluate_without_engine():
    pf = case1_portfolio()
    stale = MarketSnapshot(1, feed(1, drop={"SMALL"}).quotes, {"SMALL": PriceQuote(PRICES["SMALL"], 0)})
    d = PreTradeGate(UNIVERSE).evaluate(Order("c1", "C001", "BLUE", Side.SELL, 7), moderate_policy(), pf, stale)
    assert not d.approved and {r.rule for r in d.failures} == {"LIM_STALE_UNVERIFIABLE"}


def test_manager_proposes_nothing_on_unverifiable_days():
    pf = case1_portfolio()
    view = MarketSnapshot(1, feed(1, drop={"SMALL"}).quotes, {"SMALL": PriceQuote(PRICES["SMALL"], 0)})
    exp = exposures(Holdings(pf.cash, pf.positions), view, UNIVERSE)
    cfg = default_strategy()
    mgr = PortfolioManagerAgent("C001", cfg)
    plan = mgr.decide(1, pf, exp, moderate_policy(), view, UNIVERSE, RiskModel(UNIVERSE, cfg.risk), 1.0, {})
    assert plan.frozen and plan.orders == () and plan.deferred == ("SMALL",)
    band = PortfolioManagerAgent("C001", cfg, stale_holdings_policy="worst_case_band")
    plan = band.decide(1, pf, exp, moderate_policy(), view, UNIVERSE, RiskModel(UNIVERSE, cfg.risk), 1.0, {})
    assert not plan.frozen and plan.orders  # the old mode would trade (the BLUE trim)
