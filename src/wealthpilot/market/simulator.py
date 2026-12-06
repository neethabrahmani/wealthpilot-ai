"""Seeded synthetic market: about 504 trading days (two years) across several asset classes.

The model, step by step for each day ``t``:

1. **Regime.** A Markov chain moves between regimes (e.g. calm, normal,
   stressed, crisis). Each regime scales the market drift and volatility.
2. **Volatility clustering (GARCH(1,1)).** Today's variance depends on
   yesterday's variance and yesterday's shock:
   ``h[t+1] = omega + alpha * eps[t]**2 + beta * h[t]``.
   A big move (such as a crash) raises tomorrow's volatility, so turbulent
   days come in clusters, as in real markets.
3. **Fat tails.** Shocks are drawn from a Student-t distribution (scaled to
   unit variance), which produces extreme days far more often than a normal
   distribution would.
4. **One-factor returns.** Each asset's log-return is
   ``alpha_i + beta_i * market_factor + own_noise_i``. Assets with a high
   beta fall hardest in a crash; T-bills (beta 0) barely move.
5. **Jump events.** Crashes and rallies are scheduled in advance from the
   seed and added to the market factor on their day.
6. **Liquidity shocks.** For a window of days, some instruments take
   ``multiplier`` times longer to sell and may be halted (no quote).
7. **Data quality.** Some quotes are missing, and some are stale (an
   older price published with its older ``as_of_day``). The true price is
   kept separately for measuring performance later.

Separate random streams are used for regimes and returns, events and data
quality. Changing the data-quality settings therefore does not change the
price path, which makes experiments comparable.

Prices are simulated in float (it is a model of randomness, not a ledger),
then published as ``Decimal`` rounded to the cent and floored at
``min_price``. The ledger itself stays exact in ``Decimal``.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, replace
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Mapping

from wealthpilot.domain import AssetClass, Instrument, MarketSnapshot, PriceQuote
from wealthpilot.domain.money import CENT

from .config import MarketConfig

MAX_LOG_RETURN = 3.0  # clamp a single day's log-return (about x20 or /20) to keep the model sane
GARCH_CAP = 50.0  # variance may not exceed 50x its long-run level


@dataclass(frozen=True, slots=True)
class LiquidityShock:
    start_day: int
    end_day: int  # inclusive
    symbols: frozenset[str]


@dataclass(frozen=True, slots=True)
class MarketEvents:
    crash_days: Mapping[int, float]  # day -> simple return of the market factor jump
    rally_days: Mapping[int, float]
    liquidity_shocks: tuple[LiquidityShock, ...]


@dataclass(frozen=True, slots=True)
class MarketDay:
    day: int
    regime: str
    snapshot: MarketSnapshot  # what traders see: may be missing or stale for some symbols
    true_prices: Mapping[str, Decimal]  # actual price, for valuation and metrics
    liquidity_days: Mapping[str, int]  # effective days-to-liquidate today (stressed during shocks)
    events: tuple[str, ...]  # e.g. ("crash -9.1%", "liquidity_shock")
    missing: frozenset[str]
    stale: frozenset[str]
    halted: frozenset[str]


class MarketPath:
    """The full simulated history plus convenience accessors."""

    def __init__(self, config: MarketConfig, seed: int, days: tuple[MarketDay, ...], events: MarketEvents):
        self.config = config
        self.seed = seed
        self.days = days
        self.events = events
        self._base_universe = config.universe

    def __len__(self) -> int:
        return len(self.days)

    @property
    def universe(self) -> dict[str, Instrument]:
        return dict(self._base_universe)

    def instruments_on(self, day: int) -> dict[str, Instrument]:
        """Instrument universe with *today's* liquidity (used to build the day's gate)."""
        liq = self.days[day].liquidity_days
        return {s: (replace(i, liquidity_days=liq[s]) if liq[s] != i.liquidity_days else i)
                for s, i in self._base_universe.items()}

    def true_series(self, symbol: str) -> list[Decimal]:
        return [d.true_prices[symbol] for d in self.days]

    def log_returns(self, symbol: str) -> list[float]:
        s = self.true_series(symbol)
        return [math.log(float(b) / float(a)) for a, b in zip(s, s[1:])]

    def summary(self) -> dict:
        first, last = self.days[0].true_prices, self.days[-1].true_prices
        regimes: dict[str, int] = {}
        for d in self.days:
            regimes[d.regime] = regimes.get(d.regime, 0) + 1
        equities = [a.instrument.symbol for a in self.config.assets if a.instrument.asset_class is AssetClass.EQUITY]
        index = [sum(float(d.true_prices[s] / first[s]) for s in equities) / max(1, len(equities)) for d in self.days]
        peak, mdd = index[0], 0.0
        for v in index:
            peak = max(peak, v)
            mdd = min(mdd, v / peak - 1)
        return {
            "seed": self.seed,
            "trading_days": len(self.days),
            "regime_days": regimes,
            "crashes": {d: round(r, 4) for d, r in sorted(self.events.crash_days.items())},
            "rallies": {d: round(r, 4) for d, r in sorted(self.events.rally_days.items())},
            "liquidity_shocks": len(self.events.liquidity_shocks),
            "missing_quotes": sum(len(d.missing) for d in self.days),
            "stale_quotes": sum(len(d.stale) for d in self.days),
            "halted_quotes": sum(len(d.halted) for d in self.days),
            "equity_index_return": round(index[-1] - 1, 4),
            "equity_index_max_drawdown": round(mdd, 4),
            "total_return": {s: round(float(last[s] / first[s]) - 1, 4) for s in sorted(first)},
        }


class MarketSimulator:
    def __init__(self, config: MarketConfig, seed: int):
        if isinstance(seed, bool) or not isinstance(seed, int):
            raise TypeError("seed must be an int")
        self.config = config
        self.seed = seed

    def _rng(self, stream: str) -> random.Random:
        return random.Random(f"wealthpilot:{self.seed}:{stream}")

    # ------------------------------------------------------------------ helpers

    def _student_t(self, rng: random.Random) -> float:
        """Student-t draw rescaled to unit variance."""
        nu = self.config.student_t_dof
        chi2 = rng.gammavariate(nu / 2.0, 2.0)
        return rng.gauss(0.0, 1.0) / math.sqrt(chi2 / nu) * math.sqrt((nu - 2.0) / nu)

    def _schedule_events(self) -> MarketEvents:
        cfg, ev = self.config, self.config.events
        rng = self._rng("events")
        T = cfg.trading_days
        crashes: dict[int, float] = {}
        rallies: dict[int, float] = {}
        shocks: list[LiquidityShock] = []
        tradable = [a.instrument.symbol for a in cfg.assets if a.instrument.asset_class is not AssetClass.CASH_EQUIVALENT]
        for day in range(1, T):
            if rng.random() < ev.crash_prob_per_day:
                crashes[day] = rng.uniform(*ev.crash_return_range)
            elif rng.random() < ev.rally_prob_per_day:
                rallies[day] = rng.uniform(*ev.rally_return_range)
            if tradable and rng.random() < ev.liquidity_shock_prob_per_day:
                length = rng.randint(*ev.liquidity_shock_duration_range)
                k = max(1, round(ev.liquidity_shock_breadth * len(tradable)))
                shocks.append(LiquidityShock(day, min(T - 1, day + length - 1), frozenset(rng.sample(tradable, k))))
        if T > 2 and ev.guarantee_crash and not crashes:
            day = rng.randint(1, T - 1)
            rallies.pop(day, None)
            crashes[day] = rng.uniform(*ev.crash_return_range)
        if T > 2 and ev.guarantee_rally and not rallies:
            free = [d for d in range(1, T) if d not in crashes]
            if free:
                rallies[rng.choice(free)] = rng.uniform(*ev.rally_return_range)
        return MarketEvents(crashes, rallies, tuple(shocks))

    # --------------------------------------------------------------------- run

    def run(self) -> MarketPath:
        cfg = self.config
        events = self._schedule_events()
        rng_ret, rng_reg, rng_dq = self._rng("returns"), self._rng("regimes"), self._rng("data")
        dpy = cfg.days_per_year
        regimes = {r.name: r for r in cfg.regimes}
        names = [r.name for r in cfg.regimes]
        matrix = dict(zip(names, cfg.transition_matrix))
        alpha, beta = cfg.garch_alpha, cfg.garch_beta
        floor = float(cfg.min_price)

        m_var = (cfg.market_annual_vol ** 2) / dpy
        m_h = m_var
        assets = cfg.assets
        idio_var = [(a.idio_vol ** 2) / dpy for a in assets]
        idio_h = list(idio_var)
        prices = [float(a.start_price) for a in assets]
        true_hist: list[dict[str, Decimal]] = []
        days: list[MarketDay] = []
        regime = cfg.initial_regime

        for t in range(cfg.trading_days):
            ev_labels: list[str] = []
            if t > 0:
                # 1. regime transition
                regime = rng_reg.choices(names, weights=matrix[regime])[0]
                rs = regimes[regime]
                # 2-5. market factor with GARCH vol, fat tails and jumps
                # GARCH is updated with the *unscaled* shock (plus any jump). Feeding the
                # regime-scaled shock back in makes persistence alpha*vol_mult^2 + beta > 1 in
                # stressed regimes, and volatility explodes (see docs/ai_audit_log.md).
                m_base = math.sqrt(m_h) * self._student_t(rng_ret)
                jump = 0.0
                if t in events.crash_days:
                    jump += math.log1p(events.crash_days[t])
                    ev_labels.append(f"crash {events.crash_days[t]:+.1%}")
                if t in events.rally_days:
                    jump += math.log1p(events.rally_days[t])
                    ev_labels.append(f"rally {events.rally_days[t]:+.1%}")
                m_drift = cfg.market_annual_drift * rs.drift_mult / dpy
                factor = m_drift + rs.vol_mult * m_base + jump
                if m_var:
                    m_h = min(GARCH_CAP * m_var, m_var * (1 - alpha - beta) + alpha * (m_base + jump) ** 2 + beta * m_h)
                for i, a in enumerate(assets):
                    base = math.sqrt(idio_h[i]) * self._student_t(rng_ret)
                    if idio_var[i]:
                        idio_h[i] = min(GARCH_CAP * idio_var[i],
                                        idio_var[i] * (1 - alpha - beta) + alpha * base ** 2 + beta * idio_h[i])
                    own_alpha = (a.annual_drift - a.beta * cfg.market_annual_drift) / dpy
                    r = own_alpha + a.beta * factor + rs.vol_mult * base
                    r = max(-MAX_LOG_RETURN, min(MAX_LOG_RETURN, r))
                    prices[i] = max(floor, prices[i] * math.exp(r))

            true_today = {a.instrument.symbol: _to_cents(p, cfg.min_price) for a, p in zip(assets, prices)}
            true_hist.append(true_today)

            # 6. liquidity shocks
            shocked: set[str] = set()
            for shock in events.liquidity_shocks:
                if shock.start_day <= t <= shock.end_day:
                    shocked |= shock.symbols
            if shocked:
                ev_labels.append("liquidity_shock")
            liq = {a.instrument.symbol: a.instrument.liquidity_days * (cfg.events.liquidity_shock_multiplier
                                                                       if a.instrument.symbol in shocked else 1)
                   for a in assets}

            # 7. published quotes (data-quality defects + trading halts)
            dq = cfg.data_quality
            quotes: dict[str, PriceQuote] = {}
            missing, stale, halted = set(), set(), set()
            for a in assets:
                s = a.instrument.symbol
                u = rng_dq.random()
                h = rng_dq.random()
                age = rng_dq.randint(*dq.stale_age_range)
                if s in shocked and h < cfg.events.halt_prob_during_shock:
                    halted.add(s)
                elif u < dq.missing_price_prob:
                    missing.add(s)
                elif u < dq.missing_price_prob + dq.stale_price_prob and t - age >= 0:
                    stale.add(s)
                    quotes[s] = PriceQuote(true_hist[t - age][s], t - age)
                else:
                    quotes[s] = PriceQuote(true_today[s], t)

            days.append(MarketDay(t, regime, MarketSnapshot(t, quotes), true_today, liq, tuple(ev_labels),
                                  frozenset(missing), frozenset(stale), frozenset(halted)))
        return MarketPath(cfg, self.seed, tuple(days), events)


def _to_cents(price: float, min_price: Decimal) -> Decimal:
    value = Decimal(price).quantize(CENT, rounding=ROUND_HALF_EVEN)
    return max(value, min_price)
