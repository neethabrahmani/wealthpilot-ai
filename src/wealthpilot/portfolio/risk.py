"""Risk model learned only from published, fresh market quotes.

* **Covariance:** an exponentially weighted moving average (EWMA, the RiskMetrics method) of
  daily log-returns. Recent days count more (decay ``lambda``), so the estimate reacts to
  volatility regimes. Until an instrument has ``min_observations`` returns, a
  **prior** is used: an annual volatility by asset class plus a common correlation. A
  brand-new or rarely quoted instrument is therefore never treated as riskless.
* **Market stress:** the ratio of a fast EWMA volatility to a slow EWMA volatility of an
  equal-weight equity index. The agents never see the simulator's hidden regime; they
  infer stress from data, as a real desk would.

Floats are fine here: these are statistical estimates, not ledger amounts.
"""

from __future__ import annotations

import math
from typing import Mapping, Sequence

from wealthpilot.domain import AssetClass, Instrument, MarketSnapshot

from wealthpilot.strategy.config import RiskConfig

DAYS_PER_YEAR = 252


class RiskModel:
    def __init__(self, universe: Mapping[str, Instrument], cfg: RiskConfig):
        self.cfg = cfg
        self.universe = dict(universe)
        self.symbols = sorted(universe)
        self._last: dict[str, tuple[int, float]] = {}  # symbol -> (day, price) of last fresh quote
        self._n: dict[str, int] = {s: 0 for s in self.symbols}
        self._cov: dict[tuple[str, str], float] = {}  # EWMA of r_i * r_j (daily, zero-mean)
        self._fast = None
        self._slow = None
        self.days_observed = 0

    # ---------------------------------------------------------------- update

    def observe(self, snapshot: MarketSnapshot) -> dict[str, float]:
        """Ingest today's *fresh* quotes (stale or missing quotes are ignored). Returns today's returns."""
        lam = self.cfg.ewma_lambda
        returns: dict[str, float] = {}
        for s in self.symbols:
            q = snapshot.quotes.get(s)
            if q is None or q.as_of_day != snapshot.day or not (q.price > 0):
                continue
            price = float(q.price)
            prev = self._last.get(s)
            if prev is not None and prev[1] > 0:
                returns[s] = math.log(price / prev[1])
            self._last[s] = (snapshot.day, price)
        syms = sorted(returns)
        for i, a in enumerate(syms):
            self._n[a] += 1
            for b in syms[i:]:
                key = (a, b)
                x = returns[a] * returns[b]
                self._cov[key] = lam * self._cov[key] + (1 - lam) * x if key in self._cov else x
        equities = [returns[s] for s in syms if self.universe[s].asset_class is AssetClass.EQUITY]
        if equities:
            m = sum(equities) / len(equities)
            f, sl = self.cfg.stress_fast_lambda, self.cfg.stress_slow_lambda
            if self._fast is None:
                # Start both averages from the PRIOR daily variance of an equity index, not from the
                # first observed squared return: a single quiet first day would make the slow average
                # near zero and the stress ratio absurdly high for months (see AI audit log).
                prior = (self.cfg.prior_vol[AssetClass.EQUITY] ** 2) * (0.5 + 0.5 * self.cfg.prior_correlation) / DAYS_PER_YEAR
                self._fast = self._slow = prior
            self._fast = f * self._fast + (1 - f) * m * m
            self._slow = sl * self._slow + (1 - sl) * m * m
        self.days_observed += 1
        return returns

    # ----------------------------------------------------------------- query

    def _prior_vol(self, s: str) -> float:
        return self.cfg.prior_vol[self.universe[s].asset_class]

    def vol(self, s: str) -> float:
        """Annualised volatility estimate."""
        if self._n.get(s, 0) >= self.cfg.min_observations and (s, s) in self._cov:
            return math.sqrt(max(self._cov[(s, s)], 0.0) * DAYS_PER_YEAR)
        return self._prior_vol(s)

    def corr(self, a: str, b: str) -> float:
        if a == b:
            return 1.0
        key = (a, b) if a < b else (b, a)
        enough = min(self._n.get(a, 0), self._n.get(b, 0)) >= self.cfg.min_observations
        if enough and key in self._cov and (a, a) in self._cov and (b, b) in self._cov:
            den = math.sqrt(self._cov[(a, a)] * self._cov[(b, b)])
            if den > 0:
                return max(-0.99, min(0.99, self._cov[key] / den))
        cash = AssetClass.CASH_EQUIVALENT
        if self.universe[a].asset_class is cash or self.universe[b].asset_class is cash:
            return 0.0
        return self.cfg.prior_correlation

    def portfolio_vol(self, weights: Mapping[str, float]) -> float:
        """Ex-ante annualised volatility of a weight vector (cash has zero risk)."""
        items = [(s, w) for s, w in weights.items() if w]
        vols = {s: self.vol(s) for s, _ in items}
        var = 0.0
        for i, (a, wa) in enumerate(items):
            var += (wa * vols[a]) ** 2
            for b, wb in items[i + 1:]:
                var += 2 * wa * wb * vols[a] * vols[b] * self.corr(a, b)
        return math.sqrt(max(var, 0.0))

    def stress_ratio(self) -> float:
        """Fast / slow equity-index volatility ratio (1.0 until enough data)."""
        if self._fast is None or self._slow is None or self._slow <= 0 or self.days_observed < self.cfg.min_observations:
            return 1.0
        return math.sqrt(self._fast / self._slow)

    def market_state(self) -> tuple[str, float]:
        """('normal' | 'stressed' | 'crisis', risk scale) inferred from observed volatility."""
        r, c = self.stress_ratio(), self.cfg
        if r >= c.crisis_vol_ratio:
            return "crisis", c.crisis_scale
        if r >= c.stress_vol_ratio:
            return "stressed", c.stress_scale
        return "normal", 1.0

    def observations(self, s: str) -> int:
        return self._n.get(s, 0)

    def vols(self, symbols: Sequence[str]) -> dict[str, float]:
        return {s: self.vol(s) for s in symbols}
