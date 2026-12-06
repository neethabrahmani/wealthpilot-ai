"""Shared, cached Phase 3 fixtures: the default scenario's market path, clients and strategy."""

from __future__ import annotations

import dataclasses
from functools import lru_cache

from wealthpilot.clients.generator import suitable_instruments
from wealthpilot.config import Scenario
from wealthpilot.portfolio.risk import RiskModel
from wealthpilot.strategy import StrategyConfig


@lru_cache(maxsize=4)
def scenario_data(market_seed: int | None = None, client_seed: int | None = None):
    s = Scenario.load()
    if market_seed is not None or client_seed is not None:
        s = s.with_seeds(market_seed, client_seed)
    path, accounts = s.build()
    return s, path, accounts


def default_strategy(**overrides) -> StrategyConfig:
    s, _, _ = scenario_data()
    return dataclasses.replace(s.strategy, **overrides)


def warmed_risk_model(days: int = 60) -> RiskModel:
    """A risk model that has observed the first ``days`` of the default market."""
    s, path, _ = scenario_data()
    rm = RiskModel(path.universe, s.strategy.risk)
    for md in path.days[:days]:
        rm.observe(md.snapshot)
    return rm


def assert_targets_valid(policy, universe, targets, cfg):
    suitable = set(suitable_instruments(policy, universe))
    buf = cfg.limit_buffer
    assert set(targets) <= suitable
    assert sum(targets.values()) <= 1 - float(policy.min_cash_weight) - cfg.cash_buffer + 1e-9
    for s, w in targets.items():
        assert w <= float(policy.max_position_weight) * buf + 1e-9
    sectors, classes = {}, {}
    for s, w in targets.items():
        sectors[universe[s].sector] = sectors.get(universe[s].sector, 0) + w
        classes[universe[s].asset_class] = classes.get(universe[s].asset_class, 0) + w
    for v in sectors.values():
        assert v <= float(policy.max_sector_weight) * buf + 1e-9
    for ac, v in classes.items():
        assert v <= float(policy.asset_class_limits.get(ac, 0)) * buf + 1e-9
