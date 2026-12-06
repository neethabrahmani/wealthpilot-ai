"""MarketDataAgent: the only door through which market information reaches the other agents.

It sees exactly what a trader would see: the published feed (possibly missing or stale quotes)
plus the engine's last-known-price book for valuation. It never sees true prices, the hidden
regime or the simulator's parameters.
"""

from __future__ import annotations

from dataclasses import dataclass

from wealthpilot.domain import MarketSnapshot
from wealthpilot.execution import ExecutionEngine
from wealthpilot.portfolio.risk import RiskModel


@dataclass(frozen=True, slots=True)
class DataQuality:
    fresh: int
    stale: int
    missing: int


class MarketDataAgent:
    def __init__(self, engine: ExecutionEngine, risk: RiskModel):
        self.engine = engine
        self.risk = risk
        self.quality_log: list[DataQuality] = []

    def on_day(self, feed: MarketSnapshot) -> MarketSnapshot:
        view = self.engine.observe(feed)  # feed + trusted fallback book
        self.risk.observe(feed)  # statistics from fresh quotes only
        fresh = sum(1 for q in feed.quotes.values() if q.as_of_day == feed.day)
        stale = len(feed.quotes) - fresh
        missing = len(self.engine.universe) - len(feed.quotes)
        self.quality_log.append(DataQuality(fresh, stale, missing))
        return view
