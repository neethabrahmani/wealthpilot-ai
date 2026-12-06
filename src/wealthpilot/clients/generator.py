"""Deterministic generator of distinct, feasible client accounts.

For each client ``i``:

1. A private random stream ``Random("wealthpilot:<seed>:client:<i>")`` is
   created. Client ``i`` is therefore the same whether you generate 10
   clients or 50, which makes experiments easy to compare.
2. An *archetype* (preservation, income, balanced, growth, aggressive...) is
   picked by weight. The archetype supplies only **ranges**; every number in
   the policy is drawn from those ranges.
3. A *liquidity need* (high, medium or low) sets how quickly the client must
   be able to sell (``max_liquidity_days``).
4. ESG sector exclusions and a restricted symbol (e.g. their employer's
   stock) are added at random.
5. **Feasibility check.** Using the Phase 1 suitability logic itself, count
   the instruments this client may buy and estimate how much of the
   portfolio can be invested within the caps. If the client could not
   be invested sensibly, or is identical to an earlier client, redraw the
   details *within the same archetype* (never switch archetype: that would bias the mix).

Every client starts fully in cash, so no account is ever in breach on day 0.
Building positions is the job of the Phase 3 agents, through the gate.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, fields
from decimal import Decimal
from typing import Mapping

from wealthpilot.compliance.invariants import suitability_violations
from wealthpilot.domain import AssetClass, ClientPolicy, Instrument, Order, Portfolio, RiskLevel, Side
from wealthpilot.domain.money import ZERO

from .config import Archetype, ClientGenConfig, LiquidityNeed


class GenerationError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class ClientAccount:
    client_id: str
    archetype: str
    liquidity_need: str
    policy: ClientPolicy
    initial_portfolio: Portfolio
    suitable_symbols: tuple[str, ...]
    investable_capacity: Decimal  # estimated max fraction of NAV investable within all caps


def _pct(rng: random.Random, lo: float, hi: float) -> Decimal:
    """Uniform draw rounded to whole percent, returned as an exact Decimal fraction."""
    return Decimal(round(rng.uniform(lo, hi) * 100)) / 100


def _weighted(rng: random.Random, items, weight_of):
    return rng.choices(items, weights=[weight_of(x) for x in items])[0]


def suitable_instruments(policy: ClientPolicy, universe: Mapping[str, Instrument]) -> list[str]:
    """Symbols this client may buy, judged by the same suitability rules as the gate."""
    return sorted(
        s for s in universe
        if not suitability_violations(Order("probe", policy.client_id, s, Side.BUY, 1), policy, universe)
    )


def investable_capacity(policy: ClientPolicy, universe: Mapping[str, Instrument], suitable: list[str]) -> Decimal:
    """Upper bound on the fraction of NAV that can be invested without breaching any cap."""
    pos = policy.max_position_weight
    by_class: dict[AssetClass, Decimal] = {}
    by_sector: dict[str, Decimal] = {}
    for s in suitable:
        inst = universe[s]
        by_class[inst.asset_class] = by_class.get(inst.asset_class, ZERO) + pos
        by_sector[inst.sector] = by_sector.get(inst.sector, ZERO) + pos
    class_cap = sum((min(v, policy.asset_class_limits.get(c, ZERO)) for c, v in by_class.items()), ZERO)
    sector_cap = sum((min(v, policy.max_sector_weight) for v in by_sector.values()), ZERO)
    return min(class_cap, sector_cap, Decimal(1) - policy.min_cash_weight)


def _signature(policy: ClientPolicy) -> tuple:
    return tuple(
        (f.name, tuple(sorted((k.value, v) for k, v in policy.asset_class_limits.items()))
         if f.name == "asset_class_limits" else
         tuple(sorted(getattr(policy, f.name))) if isinstance(getattr(policy, f.name), frozenset) else
         getattr(policy, f.name))
        for f in fields(policy) if f.name != "client_id"
    )


def _draw_policy(rng: random.Random, cid: str, arch: Archetype, need: LiquidityNeed, cfg: ClientGenConfig,
                 universe: Mapping[str, Instrument]) -> ClientPolicy:
    caps = {}
    for asset_class, (lo, hi) in arch.asset_class_caps.items():
        cap = _pct(rng, lo, hi)
        if cap > 0:
            caps[asset_class] = cap
    excluded_sectors: set[str] = set()
    if cfg.esg_sectors and rng.random() < cfg.esg_exclusion_prob:
        excluded_sectors = set(rng.sample(list(cfg.esg_sectors), rng.randint(1, len(cfg.esg_sectors))))
    restricted: set[str] = set()
    equities = sorted(s for s, i in universe.items() if i.asset_class is AssetClass.EQUITY)
    if equities and rng.random() < cfg.restricted_symbol_prob:
        restricted.add(rng.choice(equities))
    return ClientPolicy(
        client_id=cid,
        risk_tolerance=RiskLevel(rng.randint(*arch.risk_tolerance)),
        objective=rng.choice(arch.objectives),
        horizon_years=rng.randint(*arch.horizon_years),
        asset_class_limits=caps,
        max_position_weight=_pct(rng, *arch.max_position_weight),
        max_sector_weight=_pct(rng, *arch.max_sector_weight),
        min_cash_weight=_pct(rng, *arch.min_cash_weight),
        max_order_weight=max(Decimal("0.01"), _pct(rng, *arch.max_order_weight)),
        max_liquidity_days=rng.randint(*need.max_liquidity_days),
        allow_complex_products=rng.random() < arch.complex_products_prob,
        excluded_sectors=frozenset(excluded_sectors),
        excluded_symbols=frozenset(restricted),
    )


def generate_clients(config: ClientGenConfig, universe: Mapping[str, Instrument], seed: int) -> list[ClientAccount]:
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise TypeError("seed must be an int")
    if not universe:
        raise GenerationError("instrument universe is empty")
    width = max(3, len(str(config.n_clients - 1)))
    seen: set[tuple] = set()
    accounts: list[ClientAccount] = []
    lo_cash, hi_cash = (float(x) for x in config.initial_cash_range)
    for i in range(config.n_clients):
        cid = f"{config.id_prefix}{i:0{width}d}"
        rng = random.Random(f"wealthpilot:{seed}:client:{i}")
        # Archetype and liquidity need are drawn ONCE, so the population mix follows the configured
        # weights. Redrawing them on a failed feasibility check would quietly under-represent
        # archetypes that fail more often (e.g. preservation), which is a sampling bias.
        arch = _weighted(rng, config.archetypes, lambda a: a.weight)
        need = _weighted(rng, config.liquidity_needs, lambda n: n.weight)
        for _ in range(config.max_resample_attempts):
            policy = _draw_policy(rng, cid, arch, need, config, universe)
            suitable = suitable_instruments(policy, universe)
            capacity = investable_capacity(policy, universe, suitable)
            sig = _signature(policy)
            if (len(suitable) >= config.min_suitable_instruments
                    and capacity >= Decimal(str(config.min_investable_capacity)) and sig not in seen):
                break
        else:
            raise GenerationError(f"could not generate a feasible, distinct client {cid} in "
                                  f"{config.max_resample_attempts} attempts; relax the client config")
        seen.add(sig)
        cash = Decimal(int(math.exp(rng.uniform(math.log(lo_cash), math.log(hi_cash))))) if lo_cash < hi_cash \
            else config.initial_cash_range[0]
        accounts.append(ClientAccount(cid, arch.name, need.name, policy, Portfolio(cid, cash),
                                      tuple(suitable), capacity))
    return accounts


def population_summary(accounts: list[ClientAccount]) -> dict:
    def count(key):
        out: dict = {}
        for a in accounts:
            k = key(a)
            out[k] = out.get(k, 0) + 1
        return dict(sorted(out.items()))
    return {
        "clients": len(accounts),
        "archetypes": count(lambda a: a.archetype),
        "objectives": count(lambda a: a.policy.objective.value),
        "risk_tolerance": count(lambda a: int(a.policy.risk_tolerance)),
        "liquidity_needs": count(lambda a: a.liquidity_need),
        "with_esg_exclusions": sum(1 for a in accounts if a.policy.excluded_sectors),
        "with_restricted_symbol": sum(1 for a in accounts if a.policy.excluded_symbols),
        "complex_allowed": sum(1 for a in accounts if a.policy.allow_complex_products),
        "total_aum": str(sum((a.initial_portfolio.cash for a in accounts), ZERO)),
        "min_suitable_instruments": min(len(a.suitable_symbols) for a in accounts),
    }
