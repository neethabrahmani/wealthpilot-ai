"""Market simulator: horizon, determinism, stylised facts, events and data-quality defects."""

import copy
import json
import math
import statistics
from decimal import Decimal

import pytest

from wealthpilot.config import CONFIG_DIR
from wealthpilot.domain import AssetClass, PriceQuote
from wealthpilot.market import MarketConfig, MarketSimulator

RAW = json.loads((CONFIG_DIR / "market.default.json").read_text())
CFG = MarketConfig.from_dict(RAW)


def cfg_with(**updates):
    d = copy.deepcopy(RAW)
    for path, value in updates.items():
        node = d
        keys = path.split("__")
        for k in keys[:-1]:
            node = node[k]
        node[keys[-1]] = value
    return MarketConfig.from_dict(d)


@pytest.fixture(scope="module")
def path():
    return MarketSimulator(CFG, 7).run()


def test_two_year_horizon(path):
    assert len(path) == 504
    assert [d.day for d in path.days] == list(range(504))


def test_every_true_price_is_positive_cents(path):
    for d in path.days:
        assert set(d.true_prices) == set(CFG.universe)
        for p in d.true_prices.values():
            assert isinstance(p, Decimal) and p >= CFG.min_price and p == p.quantize(Decimal("0.01"))


def test_day_zero_prices_are_start_prices(path):
    for a in CFG.assets:
        assert path.days[0].true_prices[a.instrument.symbol] == a.start_price


def test_same_seed_identical():
    a, b = MarketSimulator(CFG, 99).run(), MarketSimulator(CFG, 99).run()
    assert [d.true_prices for d in a.days] == [d.true_prices for d in b.days]
    assert [d.snapshot.quotes for d in a.days] == [d.snapshot.quotes for d in b.days]
    assert a.summary() == b.summary()


def test_different_seeds_meaningfully_different():
    finals = [MarketSimulator(CFG, s).run().days[-1].true_prices["LGTECH"] for s in range(10)]
    assert len(set(finals)) == 10
    rets = [math.log(float(f) / 180) for f in finals]
    assert statistics.pstdev(rets) > 0.1  # not just tiny jitter


def test_seed_type_checked():
    with pytest.raises(TypeError):
        MarketSimulator(CFG, "7")  # type: ignore[arg-type]


def test_regimes_switch(path):
    assert len({d.regime for d in path.days}) >= 2
    assert path.days[0].regime == CFG.initial_regime


def test_guaranteed_crash_and_rally_happen_and_move_the_market(path):
    assert path.events.crash_days and path.events.rally_days
    day, size = next(iter(path.events.crash_days.items()))
    assert any(e.startswith("crash") for e in path.days[day].events)
    # high-beta equity falls on crash day by roughly beta x jump (noise allowed)
    r = math.log(float(path.days[day].true_prices["LEV2X"] / path.days[day - 1].true_prices["LEV2X"]))
    assert r < 0.5 * 2.4 * math.log1p(size)
    # T-bills (beta 0) are unaffected
    t = math.log(float(path.days[day].true_prices["TBILL"] / path.days[day - 1].true_prices["TBILL"]))
    assert abs(t) < 0.01


def test_no_events_when_disabled():
    p = MarketSimulator(cfg_with(events__crash_prob_per_day=0, events__rally_prob_per_day=0,
                                 events__guarantee_crash=False, events__guarantee_rally=False,
                                 events__liquidity_shock_prob_per_day=0), 1).run()
    assert not p.events.crash_days and not p.events.rally_days and not p.events.liquidity_shocks
    assert all(not d.events for d in p.days)


def test_volatility_clustering_across_seeds():
    """Squared returns are positively autocorrelated (GARCH effect), on average across seeds."""
    acs = []
    for seed in range(15):
        r = MarketSimulator(CFG, seed).run().log_returns("LGTECH")
        sq = [x * x for x in r]
        m = statistics.fmean(sq)
        num = sum((a - m) * (b - m) for a, b in zip(sq, sq[1:]))
        den = sum((a - m) ** 2 for a in sq)
        acs.append(num / den)
    assert statistics.fmean(acs) > 0.05, acs


def test_fat_tails_excess_kurtosis():
    r = []
    for seed in range(10):
        r += MarketSimulator(CFG, seed).run().log_returns("LGHLTH")
    m, sd = statistics.fmean(r), statistics.pstdev(r)
    kurt = statistics.fmean([((x - m) / sd) ** 4 for x in r])
    assert kurt > 4.0  # normal distribution = 3


def test_cash_equivalents_are_calm():
    vols = [statistics.pstdev(MarketSimulator(CFG, s).run().log_returns("TBILL")) * math.sqrt(252) for s in range(5)]
    assert max(vols) < 0.02


def test_liquidity_shock_raises_days_to_liquidate_and_halts():
    p = MarketSimulator(cfg_with(events__liquidity_shock_prob_per_day=0.05, events__halt_prob_during_shock=0.5), 3).run()
    assert p.events.liquidity_shocks
    shock = p.events.liquidity_shocks[0]
    sym = sorted(shock.symbols)[0]
    base = CFG.universe[sym].liquidity_days
    assert p.days[shock.start_day].liquidity_days[sym] == base * 10
    assert p.instruments_on(shock.start_day)[sym].liquidity_days == base * 10
    assert all(CFG.universe[s].asset_class is not AssetClass.CASH_EQUIVALENT for s in shock.symbols)
    halted = [s for d in p.days for s in d.halted]
    assert halted
    for d in p.days:
        for s in d.halted:
            assert s not in d.snapshot.quotes


def test_missing_and_stale_rates_and_shape():
    p = MarketSimulator(cfg_with(data_quality__missing_price_prob=0.05, data_quality__stale_price_prob=0.05), 11).run()
    n = len(p) * len(CFG.assets)
    missing = sum(len(d.missing) for d in p.days)
    stale = sum(len(d.stale) for d in p.days)
    assert 0.03 < missing / n < 0.07 and 0.03 < stale / n < 0.07
    for d in p.days:
        for s in d.missing:
            assert s not in d.snapshot.quotes
        for s in d.stale:
            q = d.snapshot.quotes[s]
            age = d.day - q.as_of_day
            assert 2 <= age <= 5
            assert q.price == p.days[q.as_of_day].true_prices[s]  # an old *real* price
        for s, q in d.snapshot.quotes.items():
            if s not in d.stale:
                assert q == PriceQuote(d.true_prices[s], d.day)


def test_data_quality_settings_do_not_change_price_path():
    """Separate random streams: dirtier data must not alter the underlying market."""
    clean = MarketSimulator(cfg_with(data_quality__missing_price_prob=0, data_quality__stale_price_prob=0), 5).run()
    dirty = MarketSimulator(cfg_with(data_quality__missing_price_prob=0.3, data_quality__stale_price_prob=0.3), 5).run()
    assert [d.true_prices for d in clean.days] == [d.true_prices for d in dirty.days]


@pytest.mark.parametrize("days", [1, 2, 3, 30])
def test_short_horizons(days):
    p = MarketSimulator(cfg_with(trading_days=days), 1).run()
    assert len(p) == days


def test_extreme_volatility_stays_finite_and_floored():
    p = MarketSimulator(cfg_with(market_factor__annual_vol=3.0, events__crash_prob_per_day=0.2,
                                 events__crash_return_range=[-0.99, -0.5]), 13).run()
    for d in p.days:
        for v in d.true_prices.values():
            assert v.is_finite() and v >= Decimal("0.01")
    floor_hits = sum(1 for d in p.days for v in d.true_prices.values() if v == Decimal("0.01"))
    assert floor_hits > 0  # the floor was actually exercised


def test_summary_fields(path):
    s = path.summary()
    assert s["trading_days"] == 504 and sum(s["regime_days"].values()) == 504
    assert s["equity_index_max_drawdown"] <= 0
