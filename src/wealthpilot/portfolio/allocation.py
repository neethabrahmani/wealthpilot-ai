"""Target allocation: a constrained, risk-budgeted optimiser.

For one client, today:

1. **Eligible set.** Instruments the client may buy, according to the *Phase 1
   suitability rules* with today's liquidity. Nothing unsuitable can ever be targeted.
2. **Raw weights.** ``tilt(objective, asset_class) / volatility`` gives inverse-volatility
   weighting (risk-parity style), nudged by the client's objective (income clients
   tilt to bonds, growth clients to equities). Expected returns are deliberately *not*
   estimated: they are notoriously noisy, and optimising on them over-fits (the
   "error maximisation" problem of mean-variance).
3. **Caps by water-filling.** Every position, sector and asset-class limit is applied at
   ``limit_buffer`` (e.g. 90%) of the policy cap. Members of a group over its cap are
   scaled down and frozen, and the freed weight is shared among the others. This repeats
   until nothing is over.
4. **Risk budget.** Bisection finds the largest risky exposure ``x`` whose ex-ante
   volatility is <= ``vol_budget(risk) x horizon_scale x risk_scale``. ``risk_scale`` comes
   from the risk agent (market stress and client drawdown).
5. **Defensive remainder.** What is left goes to suitable cash-equivalents (also capped);
   anything still left stays as cash. The ``min_cash`` floor plus ``cash_buffer`` is never invested.

Output: ``{symbol: weight}`` with every weight within its buffered cap by construction.
"""

from __future__ import annotations

from typing import Mapping

from wealthpilot.clients.generator import suitable_instruments
from wealthpilot.domain import AssetClass, ClientPolicy, Instrument, RiskLevel

from wealthpilot.strategy.config import StrategyConfig

from .risk import RiskModel

Groups = list[tuple[frozenset[str], float]]
EPS = 1e-12


def _worst_violation(w: Mapping[str, float], groups: Groups):
    worst = None
    for members, cap in groups:
        load = sum(w.get(s, 0.0) for s in members)
        if load > cap + EPS:
            over = load / max(cap, EPS)
            if worst is None or over > worst[0]:
                worst = (over, members, cap)
    return worst


def waterfill(raw: Mapping[str, float], total: float, groups: Groups) -> dict[str, float]:
    """Spread ``total`` in proportion to ``raw`` subject to group caps (sum of members <= cap).

    Returns weights summing to at most ``total`` (less if the caps bind everywhere). Every group cap
    holds on return, guaranteed by a final enforcement pass that only ever scales weights *down*.
    """
    raw = {s: r for s, r in raw.items() if r > 0}
    if total <= 0 or not raw:
        return {s: 0.0 for s in raw}
    w = {s: 0.0 for s in raw}
    frozen: set[str] = set()
    for _ in range(4 * (len(raw) + len(groups)) + 4):
        free = [s for s in raw if s not in frozen]
        remaining = total - sum(w.values())
        trial = dict(w)
        if free and remaining > EPS:
            base = sum(raw[s] for s in free)
            for s in free:
                trial[s] = w[s] + remaining * raw[s] / base
        # Always re-check every group, even when nothing is free any more: weights frozen at their
        # own caps in different steps can still jointly exceed a shared group cap.
        worst = _worst_violation(trial, groups)
        if worst is None:
            return trial
        _, members, cap = worst
        in_group = [s for s in members if s in raw]
        load = sum(trial[s] for s in in_group)
        # Scale ALL members of the violated group (including previously frozen ones) down to the
        # cap and freeze them. Scaling down never breaks another cap, so progress is monotone.
        for s in in_group:
            w[s] = trial[s] * max(cap, 0.0) / load if load > EPS else 0.0
            frozen.add(s)
        for s in raw:
            if s not in frozen:
                w[s] = 0.0
    # Safety net: enforce caps by scaling down until none is violated (terminates: loads only shrink).
    while (worst := _worst_violation(w, groups)) is not None:
        _, members, cap = worst
        load = sum(w.get(s, 0.0) for s in members)
        for s in members:
            if s in w:
                w[s] = w[s] * max(cap, 0.0) / load * (1 - 1e-12)
    return w


def _groups(symbols, universe: Mapping[str, Instrument], policy: ClientPolicy, buf: float,
            used: Mapping[str, float] | None = None) -> Groups:
    used = used or {}
    out: Groups = []
    pos_cap = float(policy.max_position_weight) * buf
    for s in symbols:
        out.append((frozenset([s]), pos_cap))
    by_sector: dict[str, set[str]] = {}
    by_class: dict[AssetClass, set[str]] = {}
    for s in symbols:
        by_sector.setdefault(universe[s].sector, set()).add(s)
        by_class.setdefault(universe[s].asset_class, set()).add(s)
    for sector, members in by_sector.items():
        out.append((frozenset(members), max(0.0, float(policy.max_sector_weight) * buf - used.get(f"s:{sector}", 0.0))))
    for ac, members in by_class.items():
        cap = float(policy.asset_class_limits.get(ac, 0)) * buf
        out.append((frozenset(members), max(0.0, cap - used.get(f"c:{ac.value}", 0.0))))
    return out


def risk_budget(policy: ClientPolicy, cfg: StrategyConfig, risk_scale: float = 1.0) -> float:
    level = RiskLevel(policy.effective_max_product_risk)
    budget = cfg.vol_budget_by_risk[level]
    if policy.horizon_years < cfg.short_horizon_years:
        budget *= cfg.short_horizon_risk_scale
    return budget * risk_scale


def target_weights(policy: ClientPolicy, universe: Mapping[str, Instrument], risk: RiskModel,
                   cfg: StrategyConfig, risk_scale: float = 1.0) -> dict[str, float]:
    eligible = suitable_instruments(policy, universe)
    cash_like = [s for s in eligible if universe[s].asset_class is AssetClass.CASH_EQUIVALENT]
    risky = [s for s in eligible if s not in cash_like]
    buf = cfg.limit_buffer
    investable = max(0.0, 1.0 - float(policy.min_cash_weight) - cfg.cash_buffer)
    budget = risk_budget(policy, cfg, risk_scale)

    raw = {s: cfg.tilt(policy.objective, universe[s].asset_class) / max(risk.vol(s), 1e-4) for s in risky}
    groups = _groups(risky, universe, policy, buf)

    def build(x: float) -> dict[str, float]:
        return waterfill(raw, x, groups)

    lo, hi = 0.0, investable
    if risky and risk.portfolio_vol(build(hi)) <= budget:
        lo = hi
    elif risky:
        for _ in range(30):
            mid = (lo + hi) / 2
            if risk.portfolio_vol(build(mid)) <= budget:
                lo = mid
            else:
                hi = mid
    weights = build(lo) if risky else {}

    # defensive remainder -> cash equivalents, respecting caps already used by risky holdings
    remainder = investable - sum(weights.values())
    if cash_like and remainder > EPS:
        used: dict[str, float] = {}
        for s, w in weights.items():
            used[f"s:{universe[s].sector}"] = used.get(f"s:{universe[s].sector}", 0.0) + w
            used[f"c:{universe[s].asset_class.value}"] = used.get(f"c:{universe[s].asset_class.value}", 0.0) + w
        cash_raw = {s: 1.0 / max(risk.vol(s), 1e-4) for s in cash_like}
        weights.update(waterfill(cash_raw, remainder, _groups(cash_like, universe, policy, buf, used)))
    return {s: w for s, w in weights.items() if w > 1e-6}
