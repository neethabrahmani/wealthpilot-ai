"""PortfolioManagerAgent: one per client; decides targets and proposes orders.

Strategies (from the strategy config):
* ``adaptive`` (the system): re-targets every ``retarget_every_days``, or sooner if the risk
  scale moves by more than 0.1 or the policy changes. It rebalances drift, obeys monitor
  flags with corrective sells and exits holdings that are no longer suitable.
* ``buy_and_hold`` (baseline): targets once, keeps buying until invested, then never sells.
  It uses the same gate, so it is also compliant, but it does not manage drift or risk.

Fail-closed days: under the gate's default ``stale_holdings_policy="fail_closed"``, a client with any
holding lacking a fresh price gets an empty, ``frozen`` plan (the gate would refuse every order).

Agents propose; only the ExecutionEngine (behind the gate) can change a portfolio.
"""

from __future__ import annotations

from typing import Mapping

from wealthpilot.compliance.projection import Exposures
from wealthpilot.domain import ClientPolicy, Instrument, MarketSnapshot, Portfolio
from wealthpilot.portfolio.allocation import target_weights
from wealthpilot.portfolio.rebalance import Plan, plan_orders
from wealthpilot.portfolio.risk import RiskModel
from wealthpilot.strategy.config import StrategyConfig


class PortfolioManagerAgent:
    def __init__(self, client_id: str, cfg: StrategyConfig, max_stale_valuation_days: int = 10,
                 stale_holdings_policy: str = "fail_closed"):
        self.client_id = client_id
        self.stale_holdings_policy = stale_holdings_policy
        self.cfg = cfg
        self.max_stale_valuation_days = max_stale_valuation_days
        self.targets: dict[str, float] | None = None
        self._target_day = -10**9
        self._target_scale = None
        self._target_policy: ClientPolicy | None = None
        self.retargets = 0

    def _needs_retarget(self, day: int, policy: ClientPolicy, scale: float) -> bool:
        if self.targets is None:
            return True
        if self.cfg.strategy == "buy_and_hold":
            return False
        return (day - self._target_day >= self.cfg.retarget_every_days
                or policy != self._target_policy
                or abs(scale - (self._target_scale or scale)) > 0.1)

    def decide(self, day: int, portfolio: Portfolio, exp: Exposures, policy: ClientPolicy, view: MarketSnapshot,
               universe: Mapping[str, Instrument], risk: RiskModel, scale: float,
               flags: Mapping[str, float]) -> Plan:
        if self._needs_retarget(day, policy, scale):
            self.targets = target_weights(policy, universe, risk, self.cfg,
                                          1.0 if self.cfg.strategy == "buy_and_hold" else scale)
            self._target_day, self._target_scale, self._target_policy = day, scale, policy
            self.retargets += 1
        if self.stale_holdings_policy == "fail_closed" and exp.stale:
            # The gate would reject every order today (LIM_STALE_UNVERIFIABLE): don't propose any.
            return Plan((), tuple(sorted(exp.stale)), {}, frozen=True)
        if self.cfg.strategy == "buy_and_hold":
            return plan_orders(self.client_id, day, portfolio, exp, self.targets, policy, view, universe, self.cfg,
                               allow_sells=False)
        # Buys are pointless if any valuation is too old: the gate would reject them anyway.
        too_stale = any(p.age > self.max_stale_valuation_days for p in exp.stale.values())
        # While any breach or possible breach is flagged, only sells: the gate's non-worsening rule
        # rejects risk-increasing trades until the breach is cured.
        return plan_orders(self.client_id, day, portfolio, exp, self.targets, policy, view, universe, self.cfg,
                           flags=flags, allow_buys=not too_stale and not flags)
