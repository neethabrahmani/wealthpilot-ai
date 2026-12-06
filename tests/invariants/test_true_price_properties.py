"""Independent property: under the default (fail-closed) gate, NO executed trade creates or
worsens a limit breach measured at TRUE prices, even when quotes are missing and the hidden
true prices jump arbitrarily (x0.1 .. x10), far outside any modelled band.

The checker below uses only ``measure_breaches`` at a snapshot of true prices that the engine
never receives. Each day some symbols have no quote; their true price is the day's price times
an arbitrary jump. Fresh quotes equal true prices (as in the simulator).
"""

from decimal import Decimal

from hypothesis import given, strategies as st

from factories import UNIVERSE
from strategies import CID, SYMBOLS, build_order, order_specs, price_maps, realistic_policies
from wealthpilot.compliance import GateConfig, measure_breaches
from wealthpilot.domain import MarketSnapshot, PriceQuote
from wealthpilot.domain.money import ZERO
from wealthpilot.execution import ExecutionEngine

STATS = {"examples": 0, "fills": 0, "fills_with_unquoted_universe": 0, "refused_unverifiable": 0}

jumps = st.integers(10, 1000).map(lambda n: Decimal(n) / 100)  # x0.10 .. x10.00
moves = st.integers(85, 115).map(lambda n: Decimal(n) / 100)  # ordinary daily moves of quoted prices
# a day: (moves of every price, {symbol without a quote today: hidden jump of its true price})
day_spec = st.tuples(st.fixed_dictionaries({s: moves for s in SYMBOLS}),
                     st.dictionaries(st.sampled_from(SYMBOLS), jumps, max_size=4))


@st.composite
def loaded_portfolios(draw):
    """(start prices, target weights): holdings of real size, several close to typical caps."""
    weights = draw(st.dictionaries(st.sampled_from(SYMBOLS), st.integers(2, 14).map(lambda n: Decimal(n) / 100),
                                   min_size=1, max_size=6))
    return draw(price_maps()), weights


def make_portfolio(prices, weights, nav=Decimal("1000000")):
    from wealthpilot.domain import Portfolio
    pos = {s: int(nav * w / prices[s]) for s, w in weights.items() if int(nav * w / prices[s]) > 0}
    spent = sum((prices[s] * q for s, q in pos.items()), ZERO)
    if spent > nav:  # extreme prices: fall back to one unit of each
        pos = {s: 1 for s in weights}
        spent = sum((prices[s] for s in weights), ZERO)
        nav = spent + nav
    return Portfolio(CID, (nav - spent).quantize(Decimal("0.01")), pos)


def run(policy, loaded, days, specs, config=None):
    prices, weights = loaded
    engine = ExecutionEngine(UNIVERSE, config=config)  # default GateConfig: fail_closed
    engine.register_client(policy, make_portfolio(prices, weights))
    per_day = max(1, len(specs) // len(days))
    i = 0
    for d, (move, dropped) in enumerate(days):
        prices = {s: max(Decimal("0.01"), (p * move[s]).quantize(Decimal("0.01"))) for s, p in prices.items()}
        feed = MarketSnapshot(d, {s: PriceQuote(p, d) for s, p in prices.items() if s not in dropped})
        true = MarketSnapshot(d, {s: PriceQuote(max(Decimal("0.01"), (p * dropped.get(s, 1)).quantize(Decimal("0.01"))), d)
                                  for s, p in prices.items()})
        for spec in specs[i:i + per_day]:
            before = engine.portfolio(CID)
            nav = before.cash + sum((true.quotes[s].price * q for s, q in before.positions.items()), ZERO)
            o = build_order(spec, f"O{i}", nav, lambda s: feed.quotes[s].price if s in feed.quotes else None)
            i += 1
            r = engine.submit(o, feed)
            after = engine.portfolio(CID)
            if any(x.startswith("LIM_STALE_UNVERIFIABLE") for x in r.reasons):
                STATS["refused_unverifiable"] += 1
            if not r.filled:
                assert after == before
                continue
            STATS["fills"] += 1
            if dropped:
                STATS["fills_with_unquoted_universe"] += 1
            if engine.gate.config.stale_holdings_policy == "fail_closed":
                assert not (set(before.positions) & set(dropped)), "filled while a holding had no fresh price"
            b0 = measure_breaches(before, policy, true, UNIVERSE)
            for label, excess in measure_breaches(after, policy, true, UNIVERSE).items():
                assert excess <= b0.get(label, ZERO), (d, label, o)
    assert not engine.halted


@given(policy=realistic_policies(), loaded=loaded_portfolios(),
       days=st.lists(day_spec, min_size=1, max_size=4), specs=st.lists(order_specs(), min_size=4, max_size=24))
def _property(policy, loaded, days, specs):
    STATS["examples"] += 1
    run(policy, loaded, days, specs)


def test_no_fill_creates_or_worsens_a_true_price_breach_with_hidden_jumps():
    _property()
    # not vacuous: trades really happened, including on days where part of the market was unquoted,
    # and the fail-closed rule really fired
    assert STATS["fills"] >= 300, STATS
    assert STATS["fills_with_unquoted_universe"] >= 50, STATS
    assert STATS["refused_unverifiable"] >= 20, STATS
    print("\n", STATS)


BAND_STATS = {"examples": 0, "violations": 0}


@given(policy=realistic_policies(), loaded=loaded_portfolios(),
       days=st.lists(day_spec, min_size=1, max_size=4), specs=st.lists(order_specs(), min_size=4, max_size=24))
def _band_property(policy, loaded, days, specs):
    BAND_STATS["examples"] += 1
    try:
        run(policy, loaded, days, specs, GateConfig(stale_holdings_policy="worst_case_band"))
    except AssertionError:
        BAND_STATS["violations"] += 1


def test_negative_control_old_band_mode_does_violate():
    """The same checker DOES find true-price violations under the old worst_case_band mode, so the
    property above is not passing for lack of power."""
    _band_property()
    assert BAND_STATS["violations"] > 0, BAND_STATS
    print("\n", BAND_STATS)
