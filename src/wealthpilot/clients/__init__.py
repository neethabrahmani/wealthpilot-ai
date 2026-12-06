"""Seeded generation of distinct, feasible client accounts."""

from .config import Archetype, ClientGenConfig, LiquidityNeed
from .generator import (
    ClientAccount, GenerationError, generate_clients, investable_capacity, population_summary, suitable_instruments,
)

__all__ = [
    "Archetype", "ClientAccount", "ClientGenConfig", "GenerationError", "LiquidityNeed", "generate_clients",
    "investable_capacity", "population_summary", "suitable_instruments",
]
