"""Property tests: for ANY seed (and perturbed configs), generated data is valid and engine-consumable."""

import copy
import json
from decimal import Decimal

from hypothesis import event, given, settings, strategies as st

from wealthpilot.clients import ClientGenConfig, generate_clients
from wealthpilot.compliance import PreTradeGate
from wealthpilot.config import CONFIG_DIR
from wealthpilot.domain import Order, Side
from wealthpilot.market import MarketConfig, MarketSimulator

M_RAW = json.loads((CONFIG_DIR / "market.default.json").read_text())
C_RAW = json.loads((CONFIG_DIR / "clients.default.json").read_text())
seeds = st.integers(min_value=0, max_value=2**63 - 1)


@st.composite
def market_configs(draw):
    d = copy.deepcopy(M_RAW)
    d["trading_days"] = draw(st.integers(2, 120))  # short horizons keep the property fast
    d["market_factor"]["annual_vol"] = draw(st.floats(0.0, 1.5))
    a = draw(st.floats(0.0, 0.3))
    d["garch"] = {"alpha": a, "beta": draw(st.floats(0.0, 0.99 - a))}
    d["student_t_dof"] = draw(st.floats(2.1, 50))
    d["events"]["crash_prob_per_day"] = draw(st.floats(0, 0.2))
    d["events"]["crash_return_range"] = sorted([draw(st.floats(-0.95, 0)), draw(st.floats(-0.95, 0))])
    d["events"]["liquidity_shock_prob_per_day"] = draw(st.floats(0, 0.2))
    miss = draw(st.floats(0, 0.5))
    d["data_quality"]["missing_price_prob"] = miss
    d["data_quality"]["stale_price_prob"] = draw(st.floats(0, 0.5))
    return MarketConfig.from_dict(d)


@settings(max_examples=60)
@given(cfg=market_configs(), seed=seeds)
def test_market_always_well_formed(cfg, seed):
    p = MarketSimulator(cfg, seed).run()
    assert len(p) == cfg.trading_days
    for d in p.days:
        for v in d.true_prices.values():
            assert v.is_finite() and v >= cfg.min_price
        for s, q in d.snapshot.quotes.items():
            assert q.price > 0 and 0 <= q.as_of_day <= d.day  # never from the future
            assert q.price == p.days[q.as_of_day].true_prices[s]
        assert d.missing.isdisjoint(d.snapshot.quotes) and d.halted.isdisjoint(d.snapshot.quotes)
        for s, days in d.liquidity_days.items():
            assert days >= cfg.universe[s].liquidity_days


@settings(max_examples=30)
@given(seed=seeds)
def test_full_horizon_any_seed(seed):
    cfg = MarketConfig.from_dict(M_RAW)
    p = MarketSimulator(cfg, seed).run()
    assert len(p) == 504
    assert p.events.crash_days and p.events.rally_days  # guaranteed by config


@settings(max_examples=40)
@given(seed=seeds, n=st.integers(1, 80))
def test_clients_always_valid_distinct_feasible(seed, n):
    d = copy.deepcopy(C_RAW)
    d["n_clients"] = n
    cfg = ClientGenConfig.from_dict(d)
    universe = MarketConfig.from_dict(M_RAW).universe
    clients = generate_clients(cfg, universe, seed)
    assert len(clients) == n and len({c.client_id for c in clients}) == n
    assert len({repr(sorted((k, repr(getattr(c.policy, k))) for k in c.policy.__dataclass_fields__ if k != "client_id"))
                for c in clients}) == n
    for c in clients:
        assert len(c.suitable_symbols) >= cfg.min_suitable_instruments
        assert c.initial_portfolio.cash > 0


@settings(max_examples=150)
@given(mseed=seeds, cseed=seeds, day=st.integers(0, 503), pick=st.integers(0, 10**6))
def test_generated_data_is_consumable_by_gate(mseed, cseed, day, pick):
    """A buy of a suitable instrument, sized to 1% of NAV, is evaluated without error;
    if the quote is good it is approved, otherwise rejected with INT_PRICE."""
    dirty = copy.deepcopy(M_RAW)  # heavy data defects so every branch below is exercised
    dirty["data_quality"].update(missing_price_prob=0.15, stale_price_prob=0.15)
    dirty["events"].update(liquidity_shock_prob_per_day=0.05, liquidity_shock_breadth=0.6, halt_prob_during_shock=0.3)
    mcfg = MarketConfig.from_dict(dirty)
    path = MarketSimulator(mcfg, mseed).run()
    clients = generate_clients(ClientGenConfig.from_dict(C_RAW), mcfg.universe, cseed)
    c = clients[pick % len(clients)]
    md = path.days[day]
    universe_today = path.instruments_on(day)
    gate = PreTradeGate(universe_today)
    symbol = c.suitable_symbols[pick % len(c.suitable_symbols)]
    price = md.true_prices[symbol]
    qty = max(1, int(c.initial_portfolio.cash * Decimal("0.01") / price))
    if qty * price > c.initial_portfolio.cash * c.policy.max_order_weight:
        qty = 1
    d = gate.evaluate(Order("o", c.client_id, symbol, Side.BUY, qty), c.policy, c.initial_portfolio, md.snapshot)
    codes = {r.rule for r in d.failures}
    if symbol in md.missing or symbol in md.halted or symbol in md.stale:
        event("bad quote -> INT_PRICE")
        assert "INT_PRICE" in codes
    elif universe_today[symbol].liquidity_days > c.policy.max_liquidity_days:
        event("liquidity shock -> SUIT_LIQUIDITY")
        assert "SUIT_LIQUIDITY" in codes  # liquidity shock made it temporarily unsuitable
    elif qty * price <= c.initial_portfolio.cash * c.policy.max_position_weight:
        event("good data -> approved")
        assert d.approved, (d.reasons, c.policy, symbol, qty)
    else:
        event("other")
