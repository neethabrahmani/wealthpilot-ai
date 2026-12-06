"""A ``MarketPath`` built from uploaded price data (no simulation involved).

It has the same shape the orchestrator reads from the synthetic simulator:
  * ``snapshot``     - the published quotes of that date (a missing row = no quote that day)
  * ``true_prices``  - for uploads there is no hidden "true" price: it is the observed price, and on
                       a day without a quote the last observed price (used for metrics only;
                       execution always needs a fresh same-day quote, enforced by the gate)
  * ``liquidity_days`` - per-date override from the upload, else the instrument's value
No regimes, crashes or liquidity shocks are invented: they simply are not present.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Mapping

from wealthpilot.domain import Instrument, MarketSnapshot, PriceQuote
from wealthpilot.market import MarketPath
from wealthpilot.market.simulator import MarketDay, MarketEvents

REGIME_LABEL = "uploaded"


class UploadedMarketPath(MarketPath):
    def __init__(self, universe: Mapping[str, Instrument], dates: list[date], days: tuple[MarketDay, ...]):
        # Deliberately not calling MarketPath.__init__: there is no simulator config or seed.
        self.config = None
        self.seed = None
        self.days = days
        self.dates = list(dates)
        self.events = MarketEvents({}, {}, ())
        self._base_universe = dict(universe)

    def summary(self) -> dict:
        return {
            "source": "uploaded",
            "trading_days": len(self.days),
            "first_date": str(self.dates[0]),
            "last_date": str(self.dates[-1]),
            "instruments": sorted(self._base_universe),
            "missing_quotes": sum(len(d.missing) for d in self.days),
            "total_return": {s: round(float(self.days[-1].true_prices[s] / self.days[0].true_prices[s]) - 1, 4)
                             for s in sorted(self._base_universe)},
        }


def build_market_path(universe: Mapping[str, Instrument], dates: list[date], prices: list[dict[str, Decimal]],
                      liquidity: list[dict[str, int]]) -> UploadedMarketPath:
    """``prices[day]`` must contain every symbol on day 0 (checked by the validator)."""
    symbols = sorted(universe)
    last: dict[str, Decimal] = {}
    days = []
    for day, (quotes, liq) in enumerate(zip(prices, liquidity)):
        last.update(quotes)
        snapshot = MarketSnapshot(day, {s: PriceQuote(p, day) for s, p in sorted(quotes.items())})
        days.append(MarketDay(
            day=day, regime=REGIME_LABEL, snapshot=snapshot,
            true_prices={s: last[s] for s in symbols},
            liquidity_days={s: liq.get(s, universe[s].liquidity_days) for s in symbols},
            events=(), missing=frozenset(s for s in symbols if s not in quotes),
            stale=frozenset(), halted=frozenset(),
        ))
    return UploadedMarketPath(universe, dates, tuple(days))
