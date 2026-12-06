"""Performance and risk metrics, measured at TRUE prices (agents never see these).

Per client: daily NAV, then annualised return, volatility, Sharpe and Sortino ratios
(excess over the risk-free rate), maximum drawdown, turnover, fees, average cash weight
and realised volatility relative to the client's risk budget.
"""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Mapping

from wealthpilot.domain import Portfolio
from wealthpilot.domain.money import ZERO

DAYS_PER_YEAR = 252


def true_nav(portfolio: Portfolio, true_prices: Mapping[str, Decimal]) -> Decimal:
    return portfolio.cash + sum((true_prices[s] * q for s, q in portfolio.positions.items()), ZERO)


@dataclass
class ClientSeries:
    nav: list[float] = field(default_factory=list)
    cash_weight: list[float] = field(default_factory=list)
    traded_notional: float = 0.0
    fees: float = 0.0
    fills: int = 0
    rejections: int = 0
    passive_breach_days: int = 0  # started the day over a cap at true prices (market-driven)
    trade_breach_days: int = 0  # the day's fills created/worsened a breach at true prices
    passive_streak: int = 0
    longest_passive_breach: int = 0  # longest run of consecutive passive-breach days


def _annualise(nav: list[float], rf: float) -> dict:
    rets = [b / a - 1 for a, b in zip(nav, nav[1:]) if a > 0]
    years = max(len(rets), 1) / DAYS_PER_YEAR
    total = nav[-1] / nav[0] - 1 if nav and nav[0] > 0 else 0.0
    ann = (1 + total) ** (1 / years) - 1 if total > -1 else -1.0
    vol = statistics.pstdev(rets) * math.sqrt(DAYS_PER_YEAR) if len(rets) > 1 else 0.0
    downside = [min(r, 0.0) for r in rets]
    dvol = math.sqrt(sum(d * d for d in downside) / max(len(downside), 1)) * math.sqrt(DAYS_PER_YEAR)
    peak, mdd = -math.inf, 0.0
    for v in nav:
        peak = max(peak, v)
        mdd = min(mdd, v / peak - 1)
    return {
        "total_return": total,
        "ann_return": ann,
        "ann_vol": vol,
        "sharpe": (ann - rf) / vol if vol > 1e-9 else 0.0,
        "sortino": (ann - rf) / dvol if dvol > 1e-9 else 0.0,
        "max_drawdown": mdd,
    }


def client_metrics(series: ClientSeries, rf: float, vol_budget: float) -> dict:
    m = _annualise(series.nav, rf)
    avg_nav = statistics.fmean(series.nav) if series.nav else 1.0
    years = max(len(series.nav) - 1, 1) / DAYS_PER_YEAR
    m.update(
        turnover=series.traded_notional / avg_nav / years if avg_nav else 0.0,
        fees=series.fees,
        avg_cash_weight=statistics.fmean(series.cash_weight) if series.cash_weight else 0.0,
        vol_budget=vol_budget,
        vol_to_budget=m["ann_vol"] / vol_budget if vol_budget > 0 else 0.0,
        fills=series.fills,
        rejections=series.rejections,
        passive_breach_days=series.passive_breach_days,
        trade_breach_days=series.trade_breach_days,
        longest_passive_breach=series.longest_passive_breach,
        final_nav=series.nav[-1] if series.nav else 0.0,
    )
    return m


def summarise(per_client: Mapping[str, dict], group_of: Mapping[str, str]) -> dict:
    keys = ["ann_return", "ann_vol", "sharpe", "sortino", "max_drawdown", "turnover", "avg_cash_weight", "vol_to_budget"]

    def agg(ids):
        out = {}
        for k in keys:
            vals = [per_client[c][k] for c in ids]
            out[k] = {"median": statistics.median(vals), "mean": statistics.fmean(vals),
                      "min": min(vals), "max": max(vals)}
        return out

    ids = sorted(per_client)
    groups: dict[str, list[str]] = {}
    for c in ids:
        groups.setdefault(group_of[c], []).append(c)
    return {
        "all_clients": agg(ids),
        "by_archetype": {g: {"clients": len(m), **{k: v["median"] for k, v in agg(m).items()}}
                         for g, m in sorted(groups.items())},
        "aggregate_nav_start": sum(per_client[c]["final_nav"] / (1 + per_client[c]["total_return"]) for c in ids),
        "aggregate_nav_end": sum(per_client[c]["final_nav"] for c in ids),
    }
