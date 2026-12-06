"""Market and client config validation: bad configs must fail loudly at load time."""

import copy
import json
from pathlib import Path

import pytest

from wealthpilot.clients import ClientGenConfig
from wealthpilot.config import CONFIG_DIR, Scenario
from wealthpilot.market import ConfigError, MarketConfig

MARKET = json.loads((CONFIG_DIR / "market.default.json").read_text())
CLIENTS = json.loads((CONFIG_DIR / "clients.default.json").read_text())


def mutate(base, fn):
    d = copy.deepcopy(base)
    fn(d)
    return d


def test_default_configs_load():
    m = MarketConfig.from_dict(MARKET)
    assert m.trading_days == 504 and len(m.assets) >= 20
    assert {a.instrument.asset_class.value for a in m.assets} == {
        "cash_equivalent", "bond", "equity", "commodity", "real_estate", "alternative"}
    c = ClientGenConfig.from_dict(CLIENTS)
    assert c.n_clients == 50 and len(c.archetypes) == 5


def test_scenario_loads_relative_paths():
    s = Scenario.load()
    assert s.market.trading_days == 504 and s.clients.n_clients == 50


@pytest.mark.parametrize("fn, msg", [
    (lambda d: d.update(trading_days=0), "trading_days"),
    (lambda d: d["transition_matrix"][0].__setitem__(0, 0.5), "transition row"),
    (lambda d: d["transition_matrix"].pop(), "one row per regime"),
    (lambda d: d["transition_matrix"][1].__setitem__(0, -0.01), "transition row"),
    (lambda d: d.update(initial_regime="boom"), "initial_regime"),
    (lambda d: d["garch"].update(alpha=0.2, beta=0.85), "stationary"),
    (lambda d: d.update(student_t_dof=2), "student_t_dof"),
    (lambda d: d["assets"].append(copy.deepcopy(d["assets"][0])), "duplicate"),
    (lambda d: d["assets"][0].update(start_price="0"), "start_price"),
    (lambda d: d["assets"][0].update(asset_class="crypto"), "bad asset"),
    (lambda d: d["assets"][0].update(risk_rating=7), "bad asset"),
    (lambda d: d["assets"][0].update(idio_vol=-0.1), "idio_vol"),
    (lambda d: d["events"].update(crash_prob_per_day=1.5), "probability"),
    (lambda d: d["events"].update(crash_return_range=[0.1, 0.2]), "crash_return_range"),
    (lambda d: d["events"].update(crash_return_range=[-0.05, -0.1]), "low"),
    (lambda d: d["events"].update(liquidity_shock_duration_range=[0, 3]), "at least 1 day"),
    (lambda d: d["data_quality"].update(missing_price_prob=0.7, stale_price_prob=0.7), "missing \\+ stale"),
    (lambda d: d["data_quality"].update(stale_age_range=[0, 2]), "stale_age_range"),
    (lambda d: d.pop("assets"), "missing required"),
])
def test_invalid_market_configs_rejected(fn, msg):
    with pytest.raises(ConfigError, match=msg):
        MarketConfig.from_dict(mutate(MARKET, fn))


@pytest.mark.parametrize("fn, msg", [
    (lambda d: d.update(n_clients=0), "n_clients"),
    (lambda d: d.update(n_clients=True), "n_clients"),
    (lambda d: [a.update(weight=0) for a in d["archetypes"].values()], "weights"),
    (lambda d: d["archetypes"]["income"].update(risk_tolerance=[2, 9]), "archetype income"),
    (lambda d: d["archetypes"]["income"].update(objectives=["get_rich"]), "archetype income"),
    (lambda d: d["archetypes"]["income"].update(objectives=[]), "objective"),
    (lambda d: d["archetypes"]["income"]["asset_class_caps"].update(bond=[0.5, 1.5]), "within \\[0, 1\\]"),
    (lambda d: d["archetypes"]["income"].update(max_order_weight=[0.0, 0.1]), "max_order_weight"),
    (lambda d: d.update(initial_cash_range=["0", "100"]), "initial_cash_range"),
    (lambda d: d.update(esg_exclusion_prob=2), "probability"),
    (lambda d: d.pop("archetypes"), "missing required"),
])
def test_invalid_client_configs_rejected(fn, msg):
    with pytest.raises(ConfigError, match=msg):
        ClientGenConfig.from_dict(mutate(CLIENTS, fn))


def test_config_files_are_valid_json(tmp_path: Path):
    for f in CONFIG_DIR.glob("*.json"):
        json.loads(f.read_text())
