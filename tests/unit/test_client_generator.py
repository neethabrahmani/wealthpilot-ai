"""Client generator: 50 distinct, feasible, reproducible clients drawn from config ranges."""

import copy
import json
from collections import Counter
from decimal import Decimal

import pytest

from wealthpilot.clients import ClientGenConfig, GenerationError, generate_clients, population_summary
from wealthpilot.clients.generator import investable_capacity, suitable_instruments
from wealthpilot.compliance.invariants import suitability_violations
from wealthpilot.config import CONFIG_DIR
from wealthpilot.domain import Order, Side
from wealthpilot.market import MarketConfig

RAW = json.loads((CONFIG_DIR / "clients.default.json").read_text())
CFG = ClientGenConfig.from_dict(RAW)
UNIVERSE = MarketConfig.load(CONFIG_DIR / "market.default.json").universe


def cfg_with(fn):
    d = copy.deepcopy(RAW)
    fn(d)
    return ClientGenConfig.from_dict(d)


@pytest.fixture(scope="module")
def clients():
    return generate_clients(CFG, UNIVERSE, 50)


def test_fifty_clients_unique_ids(clients):
    assert len(clients) == 50
    assert len({c.client_id for c in clients}) == 50
    assert clients[0].client_id == "C000" and clients[-1].client_id == "C049"


def test_every_client_is_distinct(clients):
    sigs = set()
    for c in clients:
        d = {k: getattr(c.policy, k) for k in c.policy.__dataclass_fields__ if k != "client_id"}
        d["asset_class_limits"] = tuple(sorted((k.value, v) for k, v in d["asset_class_limits"].items()))
        sigs.add(repr(sorted(d.items(), key=lambda kv: kv[0])))
    assert len(sigs) == 50


def test_population_is_diverse(clients):
    s = population_summary(clients)
    assert len(s["archetypes"]) >= 4
    assert len(s["objectives"]) >= 4
    assert len(s["risk_tolerance"]) >= 4
    assert len(s["liquidity_needs"]) == 3
    assert s["with_esg_exclusions"] > 0 and s["with_restricted_symbol"] > 0 and s["complex_allowed"] > 0
    horizons = {c.policy.horizon_years for c in clients}
    assert max(horizons) - min(horizons) >= 10


def test_values_within_archetype_ranges(clients):
    arch = {a.name: a for a in CFG.archetypes}
    needs = {n.name: n for n in CFG.liquidity_needs}
    for c in clients:
        a, p = arch[c.archetype], c.policy
        assert a.risk_tolerance[0] <= p.risk_tolerance <= a.risk_tolerance[1]
        assert p.objective in a.objectives
        assert a.horizon_years[0] <= p.horizon_years <= a.horizon_years[1]
        assert Decimal(str(a.max_position_weight[0])) <= p.max_position_weight <= Decimal(str(a.max_position_weight[1]))
        assert Decimal(str(a.min_cash_weight[0])) <= p.min_cash_weight <= Decimal(str(a.min_cash_weight[1]))
        lo, hi = needs[c.liquidity_need].max_liquidity_days
        assert lo <= p.max_liquidity_days <= hi
        for ac, cap in p.asset_class_limits.items():
            assert ac in a.asset_class_caps and 0 < cap <= Decimal(str(a.asset_class_caps[ac][1]))
        assert p.excluded_sectors <= set(CFG.esg_sectors)


def test_every_client_is_feasible_and_starts_in_cash(clients):
    for c in clients:
        assert len(c.suitable_symbols) >= CFG.min_suitable_instruments
        assert c.investable_capacity >= Decimal(str(CFG.min_investable_capacity))
        assert c.initial_portfolio.positions == {}
        assert CFG.initial_cash_range[0] <= c.initial_portfolio.cash <= CFG.initial_cash_range[1]
        assert c.initial_portfolio.client_id == c.policy.client_id == c.client_id


def test_suitable_symbols_agree_with_phase1_rules(clients):
    for c in clients:
        for s in UNIVERSE:
            ok = not suitability_violations(Order("x", c.client_id, s, Side.BUY, 1), c.policy, UNIVERSE)
            assert ok == (s in c.suitable_symbols)


def test_deterministic():
    a, b = generate_clients(CFG, UNIVERSE, 123), generate_clients(CFG, UNIVERSE, 123)
    assert a == b


def test_different_seeds_differ_substantially():
    a, b = generate_clients(CFG, UNIVERSE, 1), generate_clients(CFG, UNIVERSE, 2)
    same = sum(1 for x, y in zip(a, b) if x.policy == y.policy)
    assert same == 0
    assert population_summary(a) != population_summary(b)


def test_client_i_is_stable_when_population_grows():
    ten = generate_clients(cfg_with(lambda d: d.update(n_clients=10)), UNIVERSE, 7)
    fifty = generate_clients(CFG, UNIVERSE, 7)
    # identical unless a later-drawn duplicate forced a redraw (never happens for the first client)
    assert ten[0] == fifty[0]
    assert sum(1 for x, y in zip(ten, fifty) if x == y) >= 9


def test_archetype_mix_follows_weights_without_feasibility_bias():
    """Across many clients, each archetype's share is close to its configured weight."""
    big = generate_clients(cfg_with(lambda d: d.update(n_clients=2000)), UNIVERSE, 3)
    counts = Counter(c.archetype for c in big)
    total_w = sum(a.weight for a in CFG.archetypes)
    for a in CFG.archetypes:
        expected = a.weight / total_w
        assert abs(counts[a.name] / 2000 - expected) < 0.035, (a.name, counts[a.name] / 2000, expected)


def test_single_client():
    assert len(generate_clients(cfg_with(lambda d: d.update(n_clients=1)), UNIVERSE, 0)) == 1


def test_infeasible_config_raises_instead_of_looping():
    def impossible(d):
        for a in d["archetypes"].values():
            a["asset_class_caps"] = {"alternative": [0.5, 0.5]}  # alternatives are illiquid/complex/risky
            a["complex_products_prob"] = 0.0
    with pytest.raises(GenerationError, match="relax"):
        generate_clients(cfg_with(impossible), UNIVERSE, 0)


def test_capacity_respects_min_cash():
    c = generate_clients(CFG, UNIVERSE, 50)[0]
    assert investable_capacity(c.policy, UNIVERSE, list(c.suitable_symbols)) <= 1 - c.policy.min_cash_weight


def test_empty_universe_rejected():
    with pytest.raises(GenerationError):
        generate_clients(CFG, {}, 0)


def test_suitable_instruments_helper_is_sorted(clients):
    c = clients[0]
    assert suitable_instruments(c.policy, UNIVERSE) == list(c.suitable_symbols)
