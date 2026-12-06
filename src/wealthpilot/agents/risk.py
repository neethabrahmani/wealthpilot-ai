"""RiskAgent: turns observed market stress and each client's drawdown into a risk scale in (0, 1].

* Market stress (fast vs slow observed volatility) -> 1.0 / stress_scale / crisis_scale.
* Client drawdown control with hysteresis: if the client's drawdown from its peak exceeds
  the limit for its risk level, risk is cut (x drawdown_scale) until the drawdown recovers
  to below ``recovery_fraction`` of the limit. Hysteresis stops it flip-flopping daily.
"""

from __future__ import annotations

from decimal import Decimal

from wealthpilot.domain import ClientPolicy, RiskLevel
from wealthpilot.portfolio.risk import RiskModel
from wealthpilot.strategy.config import RiskConfig


class RiskAgent:
    def __init__(self, model: RiskModel, cfg: RiskConfig):
        self.model = model
        self.cfg = cfg
        self._peak: dict[str, Decimal] = {}
        self._derisked: dict[str, bool] = {}
        self.state_log: list[str] = []

    def market(self) -> tuple[str, float]:
        state, scale = self.model.market_state()
        return state, scale

    def end_of_day(self) -> None:
        self.state_log.append(self.model.market_state()[0])

    def client_scale(self, client_id: str, policy: ClientPolicy, nav: Decimal) -> tuple[float, float]:
        """Returns (total risk scale, drawdown) for the client."""
        peak = max(self._peak.get(client_id, nav), nav)
        self._peak[client_id] = peak
        dd = float(1 - nav / peak) if peak > 0 else 0.0
        limit = self.cfg.drawdown_limit_by_risk[RiskLevel(policy.risk_tolerance)]
        derisked = self._derisked.get(client_id, False)
        if not derisked and dd > limit:
            derisked = True
        elif derisked and dd < limit * self.cfg.drawdown_recovery_fraction:
            derisked = False
        self._derisked[client_id] = derisked
        _, market_scale = self.market()
        return market_scale * (self.cfg.drawdown_scale if derisked else 1.0), dd

    def is_derisked(self, client_id: str) -> bool:
        return self._derisked.get(client_id, False)
