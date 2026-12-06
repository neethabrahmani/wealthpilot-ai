"""Client-generation configuration: archetypes and parameter *ranges*, never fixed profiles."""

from __future__ import annotations

import json
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Mapping

from wealthpilot.domain import AssetClass, Objective, RiskLevel
from wealthpilot.domain.money import to_decimal
from wealthpilot.market.config import ConfigError, _prob, _range

FloatRange = tuple[float, float]
IntRange = tuple[int, int]


def _weight_range(name: str, pair) -> FloatRange:
    lo, hi = _range(name, pair)
    if not 0.0 <= lo <= hi <= 1.0:
        raise ConfigError(f"{name} must lie within [0, 1]")
    return lo, hi


@dataclass(frozen=True, slots=True)
class Archetype:
    name: str
    weight: float
    risk_tolerance: IntRange
    objectives: tuple[Objective, ...]
    horizon_years: IntRange
    asset_class_caps: Mapping[AssetClass, FloatRange]
    max_position_weight: FloatRange
    max_sector_weight: FloatRange
    min_cash_weight: FloatRange
    max_order_weight: FloatRange
    complex_products_prob: float

    @classmethod
    def from_dict(cls, name: str, d: dict) -> "Archetype":
        try:
            risk = _range(f"{name}.risk_tolerance", d["risk_tolerance"], integer=True)
            for r in risk:
                RiskLevel(r)
            objectives = tuple(Objective(o) for o in d["objectives"])
            if not objectives:
                raise ConfigError(f"{name}: at least one objective required")
            horizon = _range(f"{name}.horizon_years", d["horizon_years"], integer=True)
            if horizon[0] < 0:
                raise ConfigError(f"{name}: horizon must be >= 0")
            caps = {AssetClass(k): _weight_range(f"{name}.asset_class_caps.{k}", v) for k, v in d["asset_class_caps"].items()}
            if not caps:
                raise ConfigError(f"{name}: asset_class_caps must not be empty")
            weight = float(d["weight"])
            if weight < 0:
                raise ConfigError(f"{name}: weight must be >= 0")
            order = _weight_range(f"{name}.max_order_weight", d["max_order_weight"])
            if order[0] <= 0:
                raise ConfigError(f"{name}: max_order_weight must be > 0")
            return cls(
                name=name, weight=weight, risk_tolerance=risk, objectives=objectives, horizon_years=horizon,
                asset_class_caps=caps,
                max_position_weight=_weight_range(f"{name}.max_position_weight", d["max_position_weight"]),
                max_sector_weight=_weight_range(f"{name}.max_sector_weight", d["max_sector_weight"]),
                min_cash_weight=_weight_range(f"{name}.min_cash_weight", d["min_cash_weight"]),
                max_order_weight=order,
                complex_products_prob=_prob(f"{name}.complex_products_prob", d.get("complex_products_prob", 0.0)),
            )
        except (KeyError, ValueError, TypeError) as exc:
            if isinstance(exc, ConfigError):
                raise
            raise ConfigError(f"archetype {name}: {exc}") from exc


@dataclass(frozen=True, slots=True)
class LiquidityNeed:
    name: str
    weight: float
    max_liquidity_days: IntRange


@dataclass(frozen=True, slots=True)
class ClientGenConfig:
    n_clients: int
    archetypes: tuple[Archetype, ...]
    liquidity_needs: tuple[LiquidityNeed, ...]
    id_prefix: str = "C"
    initial_cash_range: tuple[Decimal, Decimal] = (Decimal("50000"), Decimal("5000000"))
    esg_exclusion_prob: float = 0.35
    esg_sectors: tuple[str, ...] = ("tobacco", "energy")
    restricted_symbol_prob: float = 0.15
    min_investable_capacity: float = 0.6
    min_suitable_instruments: int = 3
    max_resample_attempts: int = 200

    def __post_init__(self) -> None:
        if isinstance(self.n_clients, bool) or not isinstance(self.n_clients, int) or self.n_clients < 1:
            raise ConfigError("n_clients must be a positive int")
        if not self.archetypes or sum(a.weight for a in self.archetypes) <= 0:
            raise ConfigError("archetype weights must sum to > 0")
        if not self.liquidity_needs or sum(n.weight for n in self.liquidity_needs) <= 0:
            raise ConfigError("liquidity need weights must sum to > 0")
        lo, hi = self.initial_cash_range
        if not Decimal("0") < lo <= hi:
            raise ConfigError("initial_cash_range must satisfy 0 < low <= high")
        if self.max_resample_attempts < 1 or self.min_suitable_instruments < 1:
            raise ConfigError("max_resample_attempts and min_suitable_instruments must be >= 1")
        if not self.id_prefix or not self.id_prefix.strip():
            raise ConfigError("id_prefix must be non-empty")

    @classmethod
    def from_dict(cls, d: dict) -> "ClientGenConfig":
        try:
            needs = []
            for name, v in d["liquidity_needs"].items():
                days = _range(f"liquidity_needs.{name}", v["max_liquidity_days"], integer=True)
                if days[0] < 0:
                    raise ConfigError("max_liquidity_days must be >= 0")
                needs.append(LiquidityNeed(name, float(v["weight"]), days))
            cash = d.get("initial_cash_range", ["50000", "5000000"])
            return cls(
                n_clients=d["n_clients"],
                archetypes=tuple(Archetype.from_dict(k, v) for k, v in d["archetypes"].items()),
                liquidity_needs=tuple(needs),
                id_prefix=d.get("id_prefix", "C"),
                initial_cash_range=(to_decimal(str(cash[0])), to_decimal(str(cash[1]))),
                esg_exclusion_prob=_prob("esg_exclusion_prob", d.get("esg_exclusion_prob", 0.35)),
                esg_sectors=tuple(d.get("esg_sectors", ["tobacco", "energy"])),
                restricted_symbol_prob=_prob("restricted_symbol_prob", d.get("restricted_symbol_prob", 0.15)),
                min_investable_capacity=_prob("min_investable_capacity", d.get("min_investable_capacity", 0.6)),
                min_suitable_instruments=int(d.get("min_suitable_instruments", 3)),
                max_resample_attempts=int(d.get("max_resample_attempts", 200)),
            )
        except KeyError as exc:
            raise ConfigError(f"missing required client config key {exc}") from exc

    @classmethod
    def load(cls, path: str | Path) -> "ClientGenConfig":
        with open(path, encoding="utf-8") as fh:
            return cls.from_dict(json.load(fh))
