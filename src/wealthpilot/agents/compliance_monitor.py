"""ComplianceMonitorAgent: daily surveillance (it decides nothing; it detects and flags).

For every client it measures, with an implementation independent of the gate:
* point breaches: limits exceeded at the best available prices (e.g. passive drift);
* possible breaches: limits that *could* be exceeded given the uncertainty of stale
  valuations (Decision 1: stale data must never hide a breach).
Both are returned as flags. The portfolio manager must then propose corrective sells.
Findings and stale-valuation fallbacks are written to the audit trail.
"""

from __future__ import annotations

from collections import Counter

from wealthpilot.audit import AuditTrail
from wealthpilot.compliance import GateConfig, measure_breaches
from wealthpilot.compliance.projection import valuation_price
from wealthpilot.domain import ClientPolicy, MarketSnapshot, Portfolio, Universe


class ComplianceMonitorAgent:
    def __init__(self, config: GateConfig, audit: AuditTrail):
        self.config = config
        self.audit = audit
        self.stats: Counter = Counter()

    def inspect(self, day: int, portfolio: Portfolio, policy: ClientPolicy, view: MarketSnapshot,
                universe: Universe) -> dict[str, float]:
        cfg = self.config
        point = measure_breaches(portfolio, policy, view, universe)
        band = (cfg.stale_haircut_per_sqrt_day, cfg.max_stale_haircut, cfg.max_price_staleness_days)
        worst = measure_breaches(portfolio, policy, view, universe, stale_band=band)
        stale = {}
        for s in portfolio.positions:
            p = valuation_price(s, view, cfg.max_price_staleness_days)
            if p.stale:
                stale[s] = {"as_of_day": p.as_of_day, "age": p.age}
        possible_only = sorted(set(worst) - set(point))
        if point:
            self.stats["client_days_with_breach"] += 1
        if possible_only:
            self.stats["client_days_with_possible_breach_only"] += 1
        if stale:
            self.stats["client_days_with_stale_valuation"] += 1
        if point or possible_only or stale:
            self.audit.append("MONITOR", {
                "client": portfolio.client_id,
                "breaches": {k: str(v) for k, v in sorted(point.items())},
                "possible_breaches": possible_only,
                "valuation_fallbacks": stale,
            }, day)
        return {**{k: float(v) for k, v in worst.items()}, **{k: float(v) for k, v in point.items()}}
