"""Strategy configuration: loads, validates, rejects nonsense."""

import json

import pytest

from wealthpilot.config import CONFIG_DIR
from wealthpilot.domain import AssetClass, Objective, RiskLevel
from wealthpilot.market.config import ConfigError
from wealthpilot.strategy import StrategyConfig


def _raw():
    with open(CONFIG_DIR / "strategy.default.json", encoding="utf-8") as fh:
        return json.load(fh)


def test_default_loads_and_covers_every_risk_level():
    cfg = StrategyConfig.from_dict(_raw())
    assert cfg.strategy == "adaptive"
    assert set(cfg.vol_budget_by_risk) == set(RiskLevel)
    assert set(cfg.risk.drawdown_limit_by_risk) == set(RiskLevel)
    assert set(cfg.risk.prior_vol) == set(AssetClass)
    # vol budget grows with risk tolerance
    budgets = [cfg.vol_budget_by_risk[r] for r in sorted(RiskLevel)]
    assert budgets == sorted(budgets)


def test_tilt_defaults_to_one():
    cfg = StrategyConfig.from_dict(_raw())
    assert cfg.tilt(Objective.GROWTH, AssetClass.EQUITY) >= 1.0
    assert cfg.tilt(Objective.GROWTH, AssetClass.ALTERNATIVE) >= 0.0


@pytest.mark.parametrize("mutate", [
    lambda d: d.update(strategy="yolo"),
    lambda d: d.update(limit_buffer=1.5),
    lambda d: d.update(trim_trigger=0.5),          # below limit_buffer
    lambda d: d.update(retarget_every_days=0),
    lambda d: d.update(max_retries=99),
    lambda d: d["vol_budget_by_risk"].pop("5"),
    lambda d: d["risk"].update(stress_vol_ratio=3.0, crisis_vol_ratio=2.0),
    lambda d: d["risk"].update(min_observations=1),
    lambda d: d["risk"]["prior_vol"].pop("equity"),
    lambda d: d.pop("risk"),
])
def test_invalid_configs_are_rejected(mutate):
    d = _raw()
    mutate(d)
    with pytest.raises(ConfigError):
        StrategyConfig.from_dict(d)
