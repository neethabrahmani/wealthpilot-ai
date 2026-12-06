"""Allocation optimiser: water-filling caps, risk budget, suitability of every target."""

import random

import pytest

from wealthpilot.domain import AssetClass
from wealthpilot.portfolio.allocation import risk_budget, target_weights, waterfill
from wealthpilot.portfolio.risk import RiskModel

from factories import UNIVERSE, moderate_policy
from sim_helpers import assert_targets_valid, default_strategy, scenario_data, warmed_risk_model

TOL = 1e-9


def _check_caps(w, groups):
    for members, cap in groups:
        assert sum(w.get(s, 0.0) for s in members) <= cap + TOL


def test_waterfill_without_binding_caps_is_proportional():
    w = waterfill({"a": 1.0, "b": 3.0}, 0.8, [(frozenset("a"), 1.0), (frozenset("b"), 1.0)])
    assert w["a"] == pytest.approx(0.2) and w["b"] == pytest.approx(0.6)


def test_waterfill_redistributes_capped_weight():
    w = waterfill({"a": 1.0, "b": 1.0, "c": 1.0}, 0.9, [(frozenset("a"), 0.1)])
    assert w["a"] == pytest.approx(0.1)
    assert w["b"] == pytest.approx(0.4) and w["c"] == pytest.approx(0.4)


def test_waterfill_regression_frozen_members_over_shared_group_cap():
    """Regression (AI audit log): two items each frozen at their own cap in different steps
    could jointly exceed a shared group cap because the loop stopped before re-checking."""
    groups = [(frozenset(["GOLD"]), 0.072), (frozenset(["OILF"]), 0.072),
              (frozenset(["GOLD", "OILF"]), 0.099), (frozenset(["X"]), 0.072)]
    w = waterfill({"GOLD": 5.0, "OILF": 4.0, "X": 0.1}, 0.9, groups)
    _check_caps(w, groups)


def test_waterfill_fuzz_caps_always_hold():
    rng = random.Random(20261206)
    for _ in range(3000):
        syms = [f"s{i}" for i in range(rng.randint(1, 12))]
        raw = {s: rng.uniform(0.0, 10.0) for s in syms}
        groups = [(frozenset([s]), rng.uniform(0.0, 0.4)) for s in syms]
        for _ in range(rng.randint(0, 5)):
            members = frozenset(rng.sample(syms, rng.randint(1, len(syms))))
            groups.append((members, rng.uniform(0.0, 0.6)))
        total = rng.uniform(0.0, 1.0)
        w = waterfill(raw, total, groups)
        _check_caps(w, groups)
        assert sum(w.values()) <= total + TOL
        assert all(v >= 0 for v in w.values())


def test_targets_for_every_generated_client_are_suitable_and_within_buffered_caps():
    _, path, accounts = scenario_data()
    cfg = default_strategy()
    rm = warmed_risk_model(60)
    for a in accounts:
        for scale in (1.0, 0.5):
            t = target_weights(a.policy, path.universe, rm, cfg, scale)
            assert_targets_valid(a.policy, path.universe, t, cfg)
            risky = {s: w for s, w in t.items() if path.universe[s].asset_class is not AssetClass.CASH_EQUIVALENT}
            assert rm.portfolio_vol(risky) <= risk_budget(a.policy, cfg, scale) * (1 + 1e-6) + 1e-9


def test_lower_risk_scale_never_increases_risky_exposure():
    _, path, accounts = scenario_data()
    cfg = default_strategy()
    rm = warmed_risk_model(60)
    for a in accounts:
        def risky(scale):
            t = target_weights(a.policy, path.universe, rm, cfg, scale)
            return sum(w for s, w in t.items() if path.universe[s].asset_class is not AssetClass.CASH_EQUIVALENT)
        assert risky(0.5) <= risky(1.0) + 1e-9


def test_excluded_sector_and_unsuitable_products_never_targeted():
    cfg = default_strategy()
    rm = RiskModel(UNIVERSE, cfg.risk)
    policy = moderate_policy()
    t = target_weights(policy, UNIVERSE, rm, cfg)
    assert "TOBAC" not in t          # excluded sector
    assert "LEV3X" not in t and "PVTEQ" not in t  # complex / too risky / illiquid
    assert_targets_valid(policy, UNIVERSE, t, cfg)


def test_short_horizon_shrinks_risk_budget():
    cfg = default_strategy()
    long = moderate_policy(horizon_years=10)
    short = moderate_policy(horizon_years=1)
    assert risk_budget(short, cfg) == pytest.approx(risk_budget(long, cfg) * cfg.short_horizon_risk_scale)
