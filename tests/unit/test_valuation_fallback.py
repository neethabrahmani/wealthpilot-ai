"""Decision 1 and 2 safeguards: last-known-price valuation, fresh execution prices, worst-case checks.

Since the final safety review the gate's DEFAULT is ``stale_holdings_policy="fail_closed"`` (no trade
while any holding lacks a fresh price). The tests below that exercise the older, still-supported
``worst_case_band`` mode build their gate/engine with ``BAND`` explicitly; their assertions are
unchanged. The fail-closed behaviour is tested in ``test_fail_closed_stale.py``.
"""

from decimal import Decimal

import pytest

from factories import PRICES, UNIVERSE, cash_portfolio, moderate_policy, order, snapshot
from test_execution import RubberStampGate
from wealthpilot.compliance import GateConfig, PreTradeGate, measure_breaches
from wealthpilot.compliance.projection import exposures, Holdings, valuation_price, ValuationError
from wealthpilot.domain import AssetClass, ExecutionStatus, MarketSnapshot, PriceQuote, Side
from wealthpilot.execution import ExecutionEngine

D = Decimal
BAND = GateConfig(stale_holdings_policy="worst_case_band")


def feed(day, drop=(), override=None):
    """Today's feed; `drop` symbols have no quote; `override` = {sym: PriceQuote}."""
    q = {s: PriceQuote(p, day) for s, p in PRICES.items() if s not in drop}
    q.update(override or {})
    return MarketSnapshot(day, q)


def engine_with(policy=None, pf=None, config=BAND):
    e = ExecutionEngine(UNIVERSE, config=config)
    e.register_client(policy or moderate_policy(), pf or cash_portfolio())
    return e


# ------------------------------------------------------------ valuation fallback


def test_valuation_price_prefers_newest_valid_and_preserves_date():
    snap = MarketSnapshot(10, {"BLUE": PriceQuote(D("150"), 7)}, {"BLUE": PriceQuote(D("149"), 8)})
    p = valuation_price("BLUE", snap)
    assert (p.price, p.as_of_day, p.age, p.stale) == (D("149"), 8, 2, True)
    fresh = valuation_price("BLUE", MarketSnapshot(10, {"BLUE": PriceQuote(D("151"), 10)}, {"BLUE": PriceQuote(D("149"), 8)}))
    assert (fresh.price, fresh.stale) == (D("151"), False)


@pytest.mark.parametrize("bad", [PriceQuote(D("0"), 1), PriceQuote(D("-5"), 1), PriceQuote(D("NaN"), 1),
                                 PriceQuote(D("10"), 99)])  # last one is future-dated
def test_invalid_fallbacks_are_ignored(bad):
    with pytest.raises(ValuationError):
        valuation_price("BLUE", MarketSnapshot(5, {}, {"BLUE": bad}))


def test_never_priced_holding_still_fails_closed():
    with pytest.raises(ValuationError):
        exposures(Holdings(D("100"), {"BLUE": 1}), MarketSnapshot(3, {}), UNIVERSE)


def test_missing_holding_quote_uses_last_known_price_and_is_audited():
    e = engine_with()
    assert e.submit(order("BLUE", 50, order_id="b0"), feed(0)).filled
    r = e.submit(order("GOVB", 10, order_id="b1"), feed(1, drop={"BLUE"}))
    assert r.filled, r.reasons  # previously: VALUATION rejection
    decision = e.audit.of_kind("DECISION")[-1].payload
    assert decision["stale_valuations"] == {"BLUE": {"as_of_day": 0, "age": 1}}


# ------------------------------------------------- fresh execution price (Decision 2)


def test_fallback_is_never_an_execution_price():
    e = engine_with()
    e.submit(order("GOVB", 1, order_id="seed"), feed(0))  # BLUE enters the price book on day 0
    r = e.submit(order("BLUE", 1, order_id="x"), feed(1, drop={"BLUE"}))
    assert not r.filled and any(x.startswith("INT_PRICE") for x in r.reasons)


@pytest.mark.parametrize("age", [1, 2, 5])
def test_stale_feed_quote_is_never_an_execution_price(age):
    e = engine_with()
    r = e.submit(order("BLUE", 1), feed(10, override={"BLUE": PriceQuote(D("150"), 10 - age)}))
    assert not r.filled and any(x.startswith("INT_PRICE") for x in r.reasons)


def test_caller_cannot_inject_fallback_prices():
    """A caller-supplied fallback (e.g. a fake low price to hide a breach) is ignored."""
    e = engine_with(pf=cash_portfolio(cash="90000.00", BLUE=60))
    fake = MarketSnapshot(5, feed(5, drop={"BLUE"}).quotes, {"BLUE": PriceQuote(D("0.01"), 5)})
    r = e.submit(order("GOVB", 1), fake)
    assert not r.filled and any("VALUATION" in x for x in r.reasons)  # engine book has no BLUE price


# ------------------------------------------------------- worst-case guard (LIM_STALE_ROBUST)


def _sector_setup():
    policy = moderate_policy(max_position_weight=D("0.5"), max_sector_weight=D("0.20"),
                             asset_class_limits={AssetClass.BOND: D("1"), AssetClass.CASH_EQUIVALENT: D("1"),
                                                 AssetClass.EQUITY: D("0.6")})
    pf = cash_portfolio(cash="85000.00", GOVB=150)  # government sector 15,000 / 100,000 = 15%
    return policy, pf


def test_buy_safe_at_point_prices_but_unsafe_in_worst_case_is_rejected():
    policy, pf = _sector_setup()
    gate = PreTradeGate(UNIVERSE, BAND)
    o = order("TBILL", 80)  # +4,000 government -> 19% at point prices (cap 20%)
    fresh = gate.evaluate(o, policy, pf, feed(9))
    assert fresh.approved, fresh.reasons
    stale = MarketSnapshot(9, feed(9, drop={"GOVB"}).quotes, {"GOVB": PriceQuote(D("100.00"), 0)})  # age 9: h = 15%
    d = gate.evaluate(o, policy, pf, stale)
    assert not d.approved and {r.rule for r in d.failures} == {"LIM_STALE_ROBUST"}


def test_sell_allowed_with_stale_valuations():
    policy, pf = _sector_setup()
    stale = MarketSnapshot(9, feed(9, drop={"GOVB"}).quotes, {"GOVB": PriceQuote(D("100.00"), 0)})
    pf2 = cash_portfolio(cash="80000.00", GOVB=150, TBILL=100)
    d = PreTradeGate(UNIVERSE, BAND).evaluate(order("TBILL", 50, Side.SELL), policy, pf2, stale)
    assert d.approved, d.reasons


def test_buys_blocked_when_valuation_older_than_limit_but_sells_allowed():
    e = engine_with()
    assert e.submit(order("BLUE", 10, order_id="b0"), feed(0)).filled
    assert e.submit(order("GOVB", 10, order_id="b1"), feed(0)).filled
    day = 12  # BLUE last priced on day 0 -> age 12 > 10
    r = e.submit(order("BANK", 1, order_id="b2"), feed(day, drop={"BLUE"}))
    assert not r.filled and any("valuation too stale" in x for x in r.reasons)
    assert e.submit(order("GOVB", 5, Side.SELL, order_id="s1"), feed(day, drop={"BLUE"})).filled


def test_custom_config_threshold():
    gate = PreTradeGate(UNIVERSE, GateConfig(max_stale_valuation_days=0))
    pf = cash_portfolio(cash="90000.00", GOVB=10)
    stale = MarketSnapshot(2, feed(2, drop={"GOVB"}).quotes, {"GOVB": PriceQuote(D("100"), 1)})
    assert "LIM_STALE_ROBUST" in {r.rule for r in gate.evaluate(order("BLUE", 1), moderate_policy(), pf, stale).failures}


# ---------------------------------------------------- stale data never hides a breach


def test_worst_case_measurement_reveals_possible_hidden_breach():
    policy = moderate_policy()  # position cap 10%
    pf = cash_portfolio(cash="90200.00", GOVB=98)  # 9,800 / 100,000 = 9.8%
    stale = MarketSnapshot(9, {}, {"GOVB": PriceQuote(D("100.00"), 0)})
    assert "position GOVB" not in measure_breaches(pf, policy, stale, UNIVERSE)
    wc = measure_breaches(pf, policy, stale, UNIVERSE, stale_band=(D("0.05"), D("0.5"), 0))
    assert "position GOVB" in wc  # 9.8% x 1.15 could really be ~11%


def test_fresh_prices_give_identical_point_and_worst_case():
    pf = cash_portfolio(cash="90000.00", GOVB=100)
    band = (D("0.05"), D("0.5"), 0)
    assert measure_breaches(pf, moderate_policy(), snapshot(), UNIVERSE) == \
        measure_breaches(pf, moderate_policy(), snapshot(), UNIVERSE, stale_band=band)


# --------------------------------------------- independent post-trade checker (I8, I9)


def test_checker_catches_compromised_gate_buying_on_unreliable_valuation():
    policy, pf = _sector_setup()
    e = ExecutionEngine(UNIVERSE, gate=RubberStampGate(UNIVERSE))
    e.register_client(policy, pf)
    e.submit(order("GOVB", 1, Side.SELL, order_id="prime"), feed(0))  # GOVB into price book at day 0
    r = e.submit(order("TBILL", 80, order_id="x"), feed(9, drop={"GOVB"}))
    assert r.status is ExecutionStatus.HALTED
    assert any(v.startswith("I8") for v in r.reasons)


def test_checker_catches_execution_at_stale_price():
    e = ExecutionEngine(UNIVERSE, gate=RubberStampGate(UNIVERSE))
    e.register_client(moderate_policy(), cash_portfolio())
    r = e.submit(order("BLUE", 1), feed(5, override={"BLUE": PriceQuote(D("150"), 3)}))
    assert r.status is ExecutionStatus.HALTED and any(v.startswith("I9") for v in r.reasons)
