"""How the agents behave: risk budgets, tilts, bands and buffers. Validated on load."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping

from wealthpilot.domain import AssetClass, Objective, RiskLevel
from wealthpilot.market.config import ConfigError

STRATEGIES = ("adaptive", "buy_and_hold")


def _frac(name: str, v, lo: float = 0.0, hi: float = 1.0) -> float:
    v = float(v)
    if not lo <= v <= hi:
        raise ConfigError(f"{name} must be within [{lo}, {hi}], got {v}")
    return v


def _by_risk(name: str, d: Mapping) -> dict[RiskLevel, float]:
    out = {RiskLevel(int(k)): _frac(f"{name}[{k}]", v, 0.0, 2.0) for k, v in d.items()}
    if set(out) != set(RiskLevel):
        raise ConfigError(f"{name} must define every risk level 1-5")
    return out


@dataclass(frozen=True, slots=True)
class RiskConfig:
    ewma_lambda: float = 0.97
    min_observations: int = 20
    prior_vol: Mapping[AssetClass, float] = field(default_factory=dict)
    prior_correlation: float = 0.3
    stress_fast_lambda: float = 0.94
    stress_slow_lambda: float = 0.995
    stress_vol_ratio: float = 1.5
    crisis_vol_ratio: float = 2.2
    stress_scale: float = 0.75
    crisis_scale: float = 0.5
    drawdown_limit_by_risk: Mapping[RiskLevel, float] = field(default_factory=dict)
    drawdown_scale: float = 0.5
    drawdown_recovery_fraction: float = 0.5

    @classmethod
    def from_dict(cls, d: dict) -> "RiskConfig":
        prior = {AssetClass(k): _frac(f"prior_vol[{k}]", v, 0.0, 5.0) for k, v in d["prior_vol"].items()}
        if set(prior) != set(AssetClass):
            raise ConfigError("prior_vol must define every asset class")
        cfg = cls(
            ewma_lambda=_frac("ewma_lambda", d.get("ewma_lambda", 0.97), 0.5, 0.9999),
            min_observations=int(d.get("min_observations", 20)),
            prior_vol=prior,
            prior_correlation=_frac("prior_correlation", d.get("prior_correlation", 0.3), -0.5, 0.99),
            stress_fast_lambda=_frac("stress_fast_lambda", d.get("stress_fast_lambda", 0.94), 0.5, 0.9999),
            stress_slow_lambda=_frac("stress_slow_lambda", d.get("stress_slow_lambda", 0.995), 0.5, 0.9999),
            stress_vol_ratio=float(d.get("stress_vol_ratio", 1.5)),
            crisis_vol_ratio=float(d.get("crisis_vol_ratio", 2.2)),
            stress_scale=_frac("stress_scale", d.get("stress_scale", 0.75)),
            crisis_scale=_frac("crisis_scale", d.get("crisis_scale", 0.5)),
            drawdown_limit_by_risk=_by_risk("drawdown_limit_by_risk", d["drawdown_limit_by_risk"]),
            drawdown_scale=_frac("drawdown_scale", d.get("drawdown_scale", 0.5)),
            drawdown_recovery_fraction=_frac("drawdown_recovery_fraction", d.get("drawdown_recovery_fraction", 0.5)),
        )
        if not 1 <= cfg.stress_vol_ratio <= cfg.crisis_vol_ratio:
            raise ConfigError("need 1 <= stress_vol_ratio <= crisis_vol_ratio")
        if cfg.min_observations < 2:
            raise ConfigError("min_observations must be >= 2")
        return cfg


@dataclass(frozen=True, slots=True)
class StrategyConfig:
    strategy: str
    vol_budget_by_risk: Mapping[RiskLevel, float]
    objective_tilts: Mapping[Objective, Mapping[AssetClass, float]]
    risk: RiskConfig
    short_horizon_years: int = 3
    short_horizon_risk_scale: float = 0.7
    limit_buffer: float = 0.90
    trim_trigger: float = 0.95  # trim back to limit_buffer x cap once a weight passes trim_trigger x cap
    cash_buffer: float = 0.01
    drift_band: float = 0.02
    relative_drift_band: float = 0.25
    retarget_every_days: int = 21
    min_trade_fraction: float = 0.002
    order_size_buffer: float = 0.95
    max_retries: int = 1
    risk_free_rate: float = 0.03

    def __post_init__(self) -> None:
        if self.strategy not in STRATEGIES:
            raise ConfigError(f"strategy must be one of {STRATEGIES}")
        if self.retarget_every_days < 1:
            raise ConfigError("retarget_every_days must be >= 1")
        if not 0 <= self.max_retries <= 5:
            raise ConfigError("max_retries must be within [0, 5]")
        if not 0 < self.limit_buffer <= 1 or not 0 < self.order_size_buffer <= 1:
            raise ConfigError("buffers must be within (0, 1]")
        if not self.limit_buffer <= self.trim_trigger <= 1:
            raise ConfigError("need limit_buffer <= trim_trigger <= 1")

    def tilt(self, objective: Objective, asset_class: AssetClass) -> float:
        return self.objective_tilts.get(objective, {}).get(asset_class, 1.0)

    @classmethod
    def from_dict(cls, d: dict) -> "StrategyConfig":
        try:
            tilts = {Objective(o): {AssetClass(k): _frac(f"tilt {o}.{k}", v, 0.0, 10.0) for k, v in t.items()}
                     for o, t in d.get("objective_tilts", {}).items()}
            return cls(
                strategy=d.get("strategy", "adaptive"),
                vol_budget_by_risk=_by_risk("vol_budget_by_risk", d["vol_budget_by_risk"]),
                objective_tilts=tilts,
                risk=RiskConfig.from_dict(d["risk"]),
                short_horizon_years=int(d.get("short_horizon_years", 3)),
                short_horizon_risk_scale=_frac("short_horizon_risk_scale", d.get("short_horizon_risk_scale", 0.7)),
                limit_buffer=_frac("limit_buffer", d.get("limit_buffer", 0.9)),
                trim_trigger=_frac("trim_trigger", d.get("trim_trigger", 0.95)),
                cash_buffer=_frac("cash_buffer", d.get("cash_buffer", 0.01), 0.0, 0.5),
                drift_band=_frac("drift_band", d.get("drift_band", 0.02), 0.0, 0.5),
                relative_drift_band=_frac("relative_drift_band", d.get("relative_drift_band", 0.25), 0.0, 5.0),
                retarget_every_days=int(d.get("retarget_every_days", 21)),
                min_trade_fraction=_frac("min_trade_fraction", d.get("min_trade_fraction", 0.002), 0.0, 0.5),
                order_size_buffer=_frac("order_size_buffer", d.get("order_size_buffer", 0.95)),
                max_retries=int(d.get("max_retries", 1)),
                risk_free_rate=_frac("risk_free_rate", d.get("risk_free_rate", 0.03), -0.1, 0.5),
            )
        except (KeyError, ValueError) as exc:
            if isinstance(exc, ConfigError):
                raise
            raise ConfigError(f"bad strategy config: {exc}") from exc

    @classmethod
    def load(cls, path: str | Path) -> "StrategyConfig":
        with open(path, encoding="utf-8") as fh:
            return cls.from_dict(json.load(fh))
