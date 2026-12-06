"""Turn target weights into concrete orders (proposals only; the gate still decides).

Order of operations for one client on one day:

1. **Exits.** Holdings with target 0 (e.g. no longer suitable after a policy change) are sold.
2. **Corrective sells.** (On days with a breach or a stale valuation, *only* exits and
   corrective sells are proposed: see ``corrective_only``.) Monitor flags (a breach, or a *possible* breach under stale prices)
   lower the affected weights to ``limit_buffer x cap``, and sells bring them there.
3. **Drift sells.** Over-weight positions beyond the drift band are trimmed to target.
4. **Buys.** Only instruments suitable *today* (a liquidity shock can change that). Under-weight positions beyond the band are bought, largest gap first, limited
   by spendable cash (cash above ``min_cash + cash_buffer``, after estimated fees).

Rules of thumb:
* an instrument without a fresh quote today is never ordered (the trade is deferred);
* no order larger than ``order_size_buffer x max_order_weight x NAV``, and large moves spread
  over several days;
* no dust: orders below ``min_trade_fraction x NAV`` are skipped;
* whole units only; never sell more than held.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from typing import Mapping

from wealthpilot.compliance.invariants import suitability_violations
from wealthpilot.compliance.projection import Exposures
from wealthpilot.domain import ClientPolicy, Instrument, MarketSnapshot, Order, Portfolio, Side

from wealthpilot.strategy.config import StrategyConfig


@dataclass(frozen=True, slots=True)
class Plan:
    orders: tuple[Order, ...]
    deferred: tuple[str, ...]  # symbols we wanted to trade but had no fresh quote for
    reasons: Mapping[str, str]  # order_id -> why it was proposed
    frozen: bool = False  # True: no trade proposed because compliance cannot be verified today


def corrective_caps(flags: Mapping[str, float], current: Mapping[str, float], universe: Mapping[str, Instrument],
                    policy: ClientPolicy, buf: float) -> dict[str, float]:
    """Max weight per holding implied by breach flags (labels as produced by measure_breaches)."""
    caps: dict[str, float] = {}

    def limit(members, cap):
        load = sum(current.get(s, 0.0) for s in members)
        if load <= 0:
            return
        factor = min(1.0, cap * buf / load)
        for s in members:
            caps[s] = min(caps.get(s, 1.0), current.get(s, 0.0) * factor)

    for label in flags:
        if label.startswith("position "):
            limit([label[len("position "):]], float(policy.max_position_weight))
        elif label.startswith("sector "):
            sector = label[len("sector "):]
            limit([s for s in current if universe[s].sector == sector], float(policy.max_sector_weight))
        elif label.startswith("asset class "):
            ac = label[len("asset class "):]
            cap = float(next((v for k, v in policy.asset_class_limits.items() if k.value == ac), 0))
            limit([s for s in current if universe[s].asset_class.value == ac], cap)
        elif label == "min cash":
            need = float(policy.min_cash_weight) + 0.005  # raise cash a little above the floor
            invested = sum(current.values())
            if invested > 0:
                factor = max(0.0, (1 - need) / invested)
                for s in current:
                    caps[s] = min(caps.get(s, 1.0), current[s] * min(1.0, factor))
    return caps


def near_limit_flags(exp: Exposures, policy: ClientPolicy, universe: Mapping[str, Instrument],
                     trigger: float) -> dict[str, float]:
    """Labels whose weight is above ``trigger x cap``: trim them BEFORE they drift into a breach."""
    out: dict[str, float] = {}
    for s, w in exp.position_weights.items():
        if float(w) > trigger * float(policy.max_position_weight):
            out[f"position {s}"] = float(w)
    for sec, w in exp.sector_weights.items():
        if float(w) > trigger * float(policy.max_sector_weight):
            out[f"sector {sec}"] = float(w)
    for ac, w in exp.asset_class_weights.items():
        if float(w) > trigger * float(policy.asset_class_limits.get(ac, 0)):
            out[f"asset class {ac.value}"] = float(w)
    return out


def plan_orders(client_id: str, day: int, portfolio: Portfolio, exp: Exposures, targets: Mapping[str, float],
                policy: ClientPolicy, snapshot: MarketSnapshot, universe: Mapping[str, Instrument],
                cfg: StrategyConfig, flags: Mapping[str, float] | None = None, allow_sells: bool = True,
                allow_buys: bool = True) -> Plan:
    nav = exp.nav
    navf = float(nav)
    current = {s: float(w) for s, w in exp.position_weights.items()}
    want = dict(targets)
    breached = dict(flags or {})
    flags = {**near_limit_flags(exp, policy, universe, cfg.trim_trigger), **breached}
    caps = corrective_caps(flags, current, universe, policy, cfg.limit_buffer) if flags else {}
    for s, cap in caps.items():
        want[s] = min(want.get(s, 0.0), cap)
    # Every trade pays a fee, which lowers NAV and so RAISES every other weight a little. Hence:
    # * while a limit is breached, the gate's non-worsening rule rejects any sell except of the
    #   breached holdings themselves, so drift sells are pointless;
    # * while any holding is valued at a stale price, a breach may be hidden (a price jump bigger
    #   than the gate's worst-case band) and the fee of an unneeded sell would quietly worsen it.
    # On such days only exits and corrective (incl. preventive near-limit) sells are proposed.
    # (A stricter variant that also deferred preventive trims and exits was measured to be WORSE:
    # positions drifted into real breaches more often. See the AI audit log.)
    corrective_only = bool(breached) or bool(exp.stale)

    def unsuitable(s: str) -> bool:
        return s not in universe or bool(suitability_violations(Order("probe", client_id, s, Side.BUY, 1),
                                                                 policy, universe))

    max_order = Decimal(str(cfg.order_size_buffer)) * policy.max_order_weight * nav
    min_trade = Decimal(str(cfg.min_trade_fraction)) * nav
    orders: list[Order] = []
    reasons: dict[str, str] = {}
    deferred: list[str] = []
    seq = 0

    def fresh_price(s: str) -> Decimal | None:
        q = snapshot.quotes.get(s)
        return q.price if q is not None and q.as_of_day == day and q.price > 0 else None

    def add(side: Side, s: str, qty: int, why: str) -> None:
        nonlocal seq
        seq += 1
        oid = f"{client_id}-d{day}-{seq}"
        orders.append(Order(oid, client_id, s, side, qty))
        reasons[oid] = why

    def band(target: float) -> float:
        return max(cfg.drift_band * 0.25, min(cfg.drift_band, cfg.relative_drift_band * max(target, 1e-9)))

    # ---- sells
    if allow_sells:
        for s in sorted(current):
            tgt, cur = want.get(s, 0.0), current[s]
            corrective = s in caps and cur > caps[s] + 1e-12
            forced = s not in targets or corrective
            if corrective_only and not forced:
                continue
            if cur - tgt <= (0.0 if forced else band(tgt)):
                continue
            price = fresh_price(s)
            if price is None:
                deferred.append(s)
                continue
            held = portfolio.quantity(s)
            value = min(Decimal(str(cur - tgt)) * nav, max_order)
            # Corrective sells round UP: rounding down could give 0 units and leave a small breach
            # uncured for weeks (AI audit log 19). Never above the order-size cap, never above held.
            rounding = ROUND_CEILING if corrective and value < max_order else ROUND_FLOOR
            qty = int((value / price).to_integral_value(rounding=rounding))
            if qty * price > max_order:
                qty = int((max_order / price).to_integral_value(rounding=ROUND_FLOOR))
            if tgt == 0 and held * price <= max_order:
                qty = held  # full exit in one order when the size cap allows
            qty = min(qty, held)
            if qty <= 0 or (qty * price < min_trade and not forced):
                continue
            add(Side.SELL, s, qty, "exit" if tgt == 0 else ("corrective" if forced else "drift"))

    # ---- buys
    if allow_buys:
        sell_proceeds = sum((Decimal(o.quantity) * fresh_price(o.symbol) for o in orders), Decimal(0))
        floor = Decimal(str(float(policy.min_cash_weight) + cfg.cash_buffer)) * nav
        spendable = portfolio.cash + sell_proceeds - floor
        fee_factor = Decimal("1.002")  # leave room for commission
        gaps = sorted(((want.get(s, 0.0) - current.get(s, 0.0), s) for s in want), reverse=True)
        for gap, s in gaps:
            if gap <= band(want[s]) or spendable <= 0:
                continue
            if unsuitable(s):
                continue  # e.g. a liquidity shock made it unsuitable today: do not even propose it
            price = fresh_price(s)
            if price is None:
                deferred.append(s)
                continue
            value = min(Decimal(str(gap)) * nav, max_order, spendable / fee_factor)
            qty = int((value / price).to_integral_value(rounding=ROUND_FLOOR))
            if qty <= 0 or qty * price < min_trade:
                continue
            add(Side.BUY, s, qty, "buy to target")
            spendable -= qty * price * fee_factor
    return Plan(tuple(orders), tuple(sorted(set(deferred))), reasons)
