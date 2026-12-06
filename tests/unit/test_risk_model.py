"""RiskModel: priors, EWMA estimates, stale-data handling and stress detection."""

import math
import random
from decimal import Decimal

from wealthpilot.domain import AssetClass, MarketSnapshot, PriceQuote
from wealthpilot.portfolio.risk import DAYS_PER_YEAR, RiskModel

from sim_helpers import default_strategy, scenario_data


def _model():
    _, path, _ = scenario_data()
    return RiskModel(path.universe, default_strategy().risk), path.universe


def _feed(model, day, prices, stale=()):
    return MarketSnapshot(day, {s: PriceQuote(Decimal(str(round(p, 6))), day - (3 if s in stale else 0))
                                for s, p in prices.items()})


def _simulate(model, universe, daily_vol, days, seed=1, start_day=0, prices=None):
    rng = random.Random(seed)
    prices = prices or {s: 100.0 for s in universe}
    for d in range(start_day, start_day + days):
        common = rng.gauss(0, daily_vol)
        for s in prices:
            prices[s] *= math.exp(common + rng.gauss(0, daily_vol * 0.3))
        model.observe(_feed(model, d, prices))
    return prices


def test_prior_used_until_enough_observations():
    model, universe = _model()
    cfg = model.cfg
    s = next(s for s in universe if universe[s].asset_class is AssetClass.EQUITY)
    assert model.vol(s) == cfg.prior_vol[AssetClass.EQUITY]
    _simulate(model, universe, 0.01, cfg.min_observations - 1)  # one return fewer than needed
    assert model.vol(s) == cfg.prior_vol[AssetClass.EQUITY]
    cash = next(c for c in universe if universe[c].asset_class is AssetClass.CASH_EQUIVALENT)
    assert model.corr(s, cash) == 0.0
    assert model.corr(s, s) == 1.0


def test_ewma_vol_tracks_true_vol():
    model, universe = _model()
    daily = 0.02
    _simulate(model, universe, daily, 400)
    s = sorted(universe)[0]
    expected = math.sqrt(daily ** 2 * (1 + 0.09)) * math.sqrt(DAYS_PER_YEAR)
    assert abs(model.vol(s) - expected) / expected < 0.35  # EWMA is noisy; it must be in the right range


def test_stale_and_missing_quotes_are_ignored():
    model, universe = _model()
    prices = {s: 100.0 for s in universe}
    model.observe(_feed(model, 0, prices))
    s = sorted(universe)[0]
    prices[s] = 150.0  # a stale quote with a wild price must not create a return
    returns = model.observe(_feed(model, 1, prices, stale={s}))
    assert s not in returns
    assert model.observations(s) == 0


def test_portfolio_vol_cash_is_riskless_and_diversification_helps():
    model, universe = _model()
    eq = [s for s in sorted(universe) if universe[s].asset_class is AssetClass.EQUITY][:2]
    assert model.portfolio_vol({}) == 0.0
    single = model.portfolio_vol({eq[0]: 1.0})
    pair = model.portfolio_vol({eq[0]: 0.5, eq[1]: 0.5})
    assert pair <= single + 1e-12


def test_quiet_start_does_not_flag_stress():
    """Regression (AI audit log): a near-zero first squared return used to seed the slow average,
    which made the stress ratio huge for months. The averages now start from the prior."""
    model, universe = _model()
    prices = {s: 100.0 for s in universe}
    model.observe(_feed(model, 0, prices))
    model.observe(_feed(model, 1, prices))  # a perfectly flat day -> squared return 0
    _simulate(model, universe, 0.007, 60, start_day=2, prices=prices)
    assert model.market_state()[0] == "normal"


def test_volatility_spike_is_detected_and_scale_reduced():
    model, universe = _model()
    prices = _simulate(model, universe, 0.006, 250)
    assert model.market_state() == ("normal", 1.0)
    _simulate(model, universe, 0.04, 15, seed=2, start_day=250, prices=prices)
    state, scale = model.market_state()
    assert state in ("stressed", "crisis") and scale < 1.0


def test_default_market_mostly_normal_but_stress_detected():
    s, path, _ = scenario_data()
    model = RiskModel(path.universe, s.strategy.risk)
    states = []
    for md in path.days:
        model.observe(md.snapshot)
        states.append(model.market_state()[0])
    assert states.count("normal") > len(states) * 0.6
    assert any(x != "normal" for x in states)  # the scheduled crash is noticed
