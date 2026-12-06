"""Market simulation configuration, loaded from JSON and validated.

Every number that shapes the simulated market lives in a config file, not
in code. A different config or a different seed gives a different market,
which is how the "no hardcoding / out-of-sample data" mandate is met.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

from wealthpilot.domain import AssetClass, Instrument, RiskLevel
from wealthpilot.domain.money import to_decimal


class ConfigError(ValueError):
    pass


def _prob(name: str, value: float) -> float:
    value = float(value)
    if not (0.0 <= value <= 1.0) or math.isnan(value):
        raise ConfigError(f"{name} must be a probability in [0, 1], got {value}")
    return value


def _range(name: str, pair: Any, *, integer: bool = False) -> tuple:
    if not isinstance(pair, (list, tuple)) or len(pair) != 2:
        raise ConfigError(f"{name} must be a [low, high] pair")
    lo, hi = (int(pair[0]), int(pair[1])) if integer else (float(pair[0]), float(pair[1]))
    if lo > hi:
        raise ConfigError(f"{name}: low {lo} > high {hi}")
    return lo, hi


@dataclass(frozen=True, slots=True)
class AssetSpec:
    instrument: Instrument
    start_price: Decimal
    beta: float  # sensitivity to the market factor
    annual_drift: float
    idio_vol: float  # annualised volatility of the asset's own (idiosyncratic) noise

    @classmethod
    def from_dict(cls, d: dict) -> "AssetSpec":
        try:
            inst = Instrument(
                symbol=d["symbol"], asset_class=AssetClass(d["asset_class"]), sector=d["sector"],
                risk_rating=RiskLevel(d["risk_rating"]), liquidity_days=d["liquidity_days"],
                complex_product=bool(d["complex_product"]), min_horizon_years=d["min_horizon_years"],
            )
            start = to_decimal(str(d["start_price"]))
        except (KeyError, ValueError, TypeError) as exc:
            raise ConfigError(f"bad asset {d.get('symbol', '?')}: {exc}") from exc
        if start <= 0:
            raise ConfigError(f"{inst.symbol}: start_price must be > 0")
        idio = float(d["idio_vol"])
        if idio < 0 or not math.isfinite(idio):
            raise ConfigError(f"{inst.symbol}: idio_vol must be >= 0")
        return cls(inst, start, float(d["beta"]), float(d["annual_drift"]), idio)


@dataclass(frozen=True, slots=True)
class RegimeSpec:
    name: str
    drift_mult: float
    vol_mult: float


@dataclass(frozen=True, slots=True)
class EventConfig:
    crash_prob_per_day: float = 0.003
    crash_return_range: tuple[float, float] = (-0.15, -0.06)
    rally_prob_per_day: float = 0.003
    rally_return_range: tuple[float, float] = (0.04, 0.09)
    guarantee_crash: bool = True
    guarantee_rally: bool = True
    liquidity_shock_prob_per_day: float = 0.004
    liquidity_shock_duration_range: tuple[int, int] = (3, 15)
    liquidity_shock_breadth: float = 0.3
    liquidity_shock_multiplier: int = 10
    halt_prob_during_shock: float = 0.25

    @classmethod
    def from_dict(cls, d: dict) -> "EventConfig":
        cfg = cls(
            crash_prob_per_day=_prob("crash_prob_per_day", d.get("crash_prob_per_day", 0.003)),
            crash_return_range=_range("crash_return_range", d.get("crash_return_range", [-0.15, -0.06])),
            rally_prob_per_day=_prob("rally_prob_per_day", d.get("rally_prob_per_day", 0.003)),
            rally_return_range=_range("rally_return_range", d.get("rally_return_range", [0.04, 0.09])),
            guarantee_crash=bool(d.get("guarantee_crash", True)),
            guarantee_rally=bool(d.get("guarantee_rally", True)),
            liquidity_shock_prob_per_day=_prob("liquidity_shock_prob_per_day", d.get("liquidity_shock_prob_per_day", 0.004)),
            liquidity_shock_duration_range=_range("liquidity_shock_duration_range",
                                                  d.get("liquidity_shock_duration_range", [3, 15]), integer=True),
            liquidity_shock_breadth=_prob("liquidity_shock_breadth", d.get("liquidity_shock_breadth", 0.3)),
            liquidity_shock_multiplier=int(d.get("liquidity_shock_multiplier", 10)),
            halt_prob_during_shock=_prob("halt_prob_during_shock", d.get("halt_prob_during_shock", 0.25)),
        )
        if not -0.99 <= cfg.crash_return_range[0] <= cfg.crash_return_range[1] <= 0:
            raise ConfigError("crash_return_range must lie within [-0.99, 0]")
        if not 0 <= cfg.rally_return_range[0] <= cfg.rally_return_range[1] <= 5:
            raise ConfigError("rally_return_range must lie within [0, 5]")
        if cfg.liquidity_shock_duration_range[0] < 1:
            raise ConfigError("liquidity shocks must last at least 1 day")
        if cfg.liquidity_shock_multiplier < 1:
            raise ConfigError("liquidity_shock_multiplier must be >= 1")
        return cfg


@dataclass(frozen=True, slots=True)
class DataQualityConfig:
    missing_price_prob: float = 0.005
    stale_price_prob: float = 0.005
    stale_age_range: tuple[int, int] = (2, 5)

    @classmethod
    def from_dict(cls, d: dict) -> "DataQualityConfig":
        cfg = cls(
            missing_price_prob=_prob("missing_price_prob", d.get("missing_price_prob", 0.005)),
            stale_price_prob=_prob("stale_price_prob", d.get("stale_price_prob", 0.005)),
            stale_age_range=_range("stale_age_range", d.get("stale_age_range", [2, 5]), integer=True),
        )
        if cfg.stale_age_range[0] < 1:
            raise ConfigError("stale_age_range must start at >= 1 day")
        if cfg.missing_price_prob + cfg.stale_price_prob > 1:
            raise ConfigError("missing + stale probability must be <= 1")
        return cfg


@dataclass(frozen=True, slots=True)
class MarketConfig:
    assets: tuple[AssetSpec, ...]
    regimes: tuple[RegimeSpec, ...]
    transition_matrix: tuple[tuple[float, ...], ...]
    initial_regime: str
    trading_days: int = 504
    days_per_year: int = 252
    student_t_dof: float = 5.0
    min_price: Decimal = Decimal("0.01")
    market_annual_drift: float = 0.06
    market_annual_vol: float = 0.16
    garch_alpha: float = 0.08
    garch_beta: float = 0.90
    events: EventConfig = field(default_factory=EventConfig)
    data_quality: DataQualityConfig = field(default_factory=DataQualityConfig)

    def __post_init__(self) -> None:
        if self.trading_days < 1:
            raise ConfigError("trading_days must be >= 1")
        if self.days_per_year < 1:
            raise ConfigError("days_per_year must be >= 1")
        if not self.assets:
            raise ConfigError("at least one asset is required")
        symbols = [a.instrument.symbol for a in self.assets]
        if len(set(symbols)) != len(symbols):
            raise ConfigError("duplicate asset symbols")
        if self.student_t_dof <= 2:
            raise ConfigError("student_t_dof must be > 2 (finite variance)")
        if self.min_price <= 0:
            raise ConfigError("min_price must be > 0")
        if self.market_annual_vol < 0:
            raise ConfigError("market_annual_vol must be >= 0")
        if not (self.garch_alpha >= 0 and self.garch_beta >= 0 and self.garch_alpha + self.garch_beta < 1):
            raise ConfigError("GARCH requires alpha, beta >= 0 and alpha + beta < 1 (stationary)")
        names = [r.name for r in self.regimes]
        if not names or len(set(names)) != len(names):
            raise ConfigError("regime names must be non-empty and unique")
        if self.initial_regime not in names:
            raise ConfigError(f"initial_regime {self.initial_regime!r} is not a regime")
        if len(self.transition_matrix) != len(names):
            raise ConfigError("transition_matrix must have one row per regime")
        for name, row in zip(names, self.transition_matrix):
            if len(row) != len(names) or any(p < 0 for p in row) or abs(sum(row) - 1.0) > 1e-9:
                raise ConfigError(f"transition row for {name!r} must have {len(names)} non-negative probabilities summing to 1")
        for r in self.regimes:
            if r.vol_mult < 0:
                raise ConfigError(f"regime {r.name}: vol_mult must be >= 0")

    @property
    def universe(self) -> dict[str, Instrument]:
        return {a.instrument.symbol: a.instrument for a in self.assets}

    @classmethod
    def from_dict(cls, d: dict) -> "MarketConfig":
        try:
            mf, g = d.get("market_factor", {}), d.get("garch", {})
            return cls(
                assets=tuple(AssetSpec.from_dict(a) for a in d["assets"]),
                regimes=tuple(RegimeSpec(r["name"], float(r["drift_mult"]), float(r["vol_mult"])) for r in d["regimes"]),
                transition_matrix=tuple(tuple(float(p) for p in row) for row in d["transition_matrix"]),
                initial_regime=d["initial_regime"],
                trading_days=int(d.get("trading_days", 504)),
                days_per_year=int(d.get("days_per_year", 252)),
                student_t_dof=float(d.get("student_t_dof", 5)),
                min_price=to_decimal(str(d.get("min_price", "0.01"))),
                market_annual_drift=float(mf.get("annual_drift", 0.06)),
                market_annual_vol=float(mf.get("annual_vol", 0.16)),
                garch_alpha=float(g.get("alpha", 0.08)),
                garch_beta=float(g.get("beta", 0.90)),
                events=EventConfig.from_dict(d.get("events", {})),
                data_quality=DataQualityConfig.from_dict(d.get("data_quality", {})),
            )
        except KeyError as exc:
            raise ConfigError(f"missing required market config key {exc}") from exc

    @classmethod
    def load(cls, path: str | Path) -> "MarketConfig":
        with open(path, encoding="utf-8") as fh:
            return cls.from_dict(json.load(fh))
