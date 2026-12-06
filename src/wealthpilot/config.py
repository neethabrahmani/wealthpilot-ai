"""Scenario = seeds + config files. One JSON file fully defines a reproducible run."""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from pathlib import Path

from wealthpilot.clients import ClientAccount, ClientGenConfig, generate_clients
from wealthpilot.market import MarketConfig, MarketPath, MarketSimulator
from wealthpilot.market.config import ConfigError
from wealthpilot.strategy import StrategyConfig

CONFIG_DIR = Path(__file__).resolve().parents[2] / "config"
DEFAULT_SCENARIO = CONFIG_DIR / "scenario.default.json"


@dataclass(frozen=True, slots=True)
class Scenario:
    market_seed: int
    client_seed: int
    market: MarketConfig
    clients: ClientGenConfig
    strategy: StrategyConfig | None = None

    @classmethod
    def load(cls, path: str | Path = DEFAULT_SCENARIO) -> "Scenario":
        path = Path(path)
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
        try:
            base = path.parent
            return cls(
                market_seed=int(d["market_seed"]),
                client_seed=int(d["client_seed"]),
                market=MarketConfig.load(base / d["market_config"]),
                clients=ClientGenConfig.load(base / d["client_config"]),
                strategy=StrategyConfig.load(base / d["strategy_config"]) if "strategy_config" in d else None,
            )
        except KeyError as exc:
            raise ConfigError(f"missing scenario key {exc}") from exc

    def with_seeds(self, market_seed: int | None = None, client_seed: int | None = None) -> "Scenario":
        return replace(self, market_seed=self.market_seed if market_seed is None else market_seed,
                       client_seed=self.client_seed if client_seed is None else client_seed)

    def build(self) -> tuple[MarketPath, list[ClientAccount]]:
        path = MarketSimulator(self.market, self.market_seed).run()
        accounts = generate_clients(self.clients, self.market.universe, self.client_seed)
        return path, accounts
