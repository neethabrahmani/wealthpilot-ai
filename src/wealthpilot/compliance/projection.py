"""Project a portfolio forward through a proposed trade, without changing it.

Compliance is checked on the portfolio *as it would be after the trade*
(the "what-if" state), never on the order alone. A small order can still
push a position over its cap, and only the projected state shows that.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Mapping

from wealthpilot.domain import AssetClass, MarketSnapshot, Order, Portfolio, Side, Universe
from wealthpilot.domain.money import ZERO, fee_for, to_money


class ValuationError(Exception):
    """The portfolio cannot be valued reliably (missing price, unknown holding...)."""


@dataclass(frozen=True, slots=True)
class Holdings:
    """Cash plus quantities, allowed to be invalid (e.g. negative) for analysis."""

    cash: Decimal
    positions: Mapping[str, int]


@dataclass(frozen=True, slots=True)
class TradeProjection:
    price: Decimal
    notional: Decimal  # quantity * price, in cents
    fee: Decimal
    cash_delta: Decimal  # signed change in cash
    before: Holdings
    after: Holdings


def project(order: Order, portfolio: Portfolio, price: Decimal, fee_bps: Decimal) -> TradeProjection:
    """Compute the post-trade holdings. Pure: the input portfolio is untouched."""
    notional = to_money(price * order.quantity)
    fee = fee_for(notional, fee_bps)
    if order.side is Side.BUY:
        cash_delta, qty_delta = -(notional + fee), order.quantity
    else:
        cash_delta, qty_delta = notional - fee, -order.quantity
    after_positions = dict(portfolio.positions)
    after_positions[order.symbol] = after_positions.get(order.symbol, 0) + qty_delta
    if after_positions[order.symbol] == 0:
        del after_positions[order.symbol]
    return TradeProjection(
        price=price,
        notional=notional,
        fee=fee,
        cash_delta=cash_delta,
        before=Holdings(portfolio.cash, dict(portfolio.positions)),
        after=Holdings(portfolio.cash + cash_delta, after_positions),
    )


@dataclass(frozen=True, slots=True)
class PricePoint:
    """The price used to value one holding, with its provenance."""

    price: Decimal
    as_of_day: int  # original quote date, preserved
    age: int  # snapshot.day - as_of_day
    stale: bool  # True if older than the freshness limit or taken from the fallback book


def _valid(quote, day: int) -> bool:
    return (quote is not None and isinstance(quote.price, Decimal) and quote.price.is_finite()
            and quote.price > ZERO and isinstance(quote.as_of_day, int) and 0 <= quote.as_of_day <= day)


def valuation_price(symbol: str, snapshot: MarketSnapshot, max_fresh_age: int = 0) -> PricePoint:
    """Best available valuation price: the newest valid quote among today's feed and the fallback book.

    Raises ValuationError if the symbol has never had a valid price (fail closed).
    """
    candidates = [q for q in (snapshot.quotes.get(symbol), snapshot.fallback_quotes.get(symbol))
                  if _valid(q, snapshot.day)]
    if not candidates:
        raise ValuationError(f"no usable price for holding {symbol}")
    best = max(candidates, key=lambda q: q.as_of_day)
    age = snapshot.day - best.as_of_day
    return PricePoint(best.price, best.as_of_day, age, age > max_fresh_age)


def stale_haircut(age: int, per_sqrt_day: Decimal, cap: Decimal) -> Decimal:
    """Half-width of the price uncertainty band for a quote of the given age (fraction of price)."""
    if age <= 0:
        return ZERO
    return min(cap, per_sqrt_day * Decimal(age).sqrt())


@dataclass(frozen=True, slots=True)
class Exposures:
    """Weights of a holdings state as fractions of NAV, plus how each holding was priced."""

    nav: Decimal
    cash_weight: Decimal
    position_weights: Mapping[str, Decimal]
    sector_weights: Mapping[str, Decimal]
    asset_class_weights: Mapping[AssetClass, Decimal]
    values: Mapping[str, Decimal] = None  # type: ignore[assignment]
    pricing: Mapping[str, PricePoint] = None  # type: ignore[assignment]
    cash: Decimal = ZERO

    @property
    def stale(self) -> dict[str, PricePoint]:
        return {s: p for s, p in (self.pricing or {}).items() if p.stale}


def exposures(holdings: Holdings, snapshot: MarketSnapshot, universe: Universe, max_fresh_age: int = 0) -> Exposures:
    """Value every holding (fresh quote, else last known price flagged stale). Raises ValuationError if impossible.

    Raising (rather than skipping an unpriced holding) is deliberate: if any
    holding cannot be valued, NAV and every weight would be wrong, so the
    caller must fail closed.
    """
    values: dict[str, Decimal] = {}
    pricing: dict[str, PricePoint] = {}
    for symbol, qty in holdings.positions.items():
        if symbol not in universe:
            raise ValuationError(f"holding {symbol} is not in the instrument universe")
        point = valuation_price(symbol, snapshot, max_fresh_age)
        pricing[symbol] = point
        values[symbol] = point.price * qty
    nav = holdings.cash + sum(values.values(), ZERO)
    if nav <= ZERO:
        raise ValuationError(f"non-positive NAV {nav}")
    sectors: dict[str, Decimal] = {}
    classes: dict[AssetClass, Decimal] = {}
    for symbol, value in values.items():
        inst = universe[symbol]
        sectors[inst.sector] = sectors.get(inst.sector, ZERO) + value / nav
        classes[inst.asset_class] = classes.get(inst.asset_class, ZERO) + value / nav
    return Exposures(
        nav=nav,
        cash_weight=holdings.cash / nav,
        position_weights={s: v / nav for s, v in values.items()},
        sector_weights=sectors,
        asset_class_weights=classes,
        values=values,
        pricing=pricing,
        cash=holdings.cash,
    )


def worst_case_weights(exp: Exposures, universe: Universe, per_sqrt_day: Decimal, cap: Decimal
                       ) -> tuple[dict[str, Decimal], Decimal]:
    """Highest possible weight of every position, sector and asset class, and the LOWEST possible
    cash weight, when each stale-valued holding may really be worth anywhere in price x [1-h, 1+h].

    For a group G, weight = V_G / (V_G + V_rest + cash) rises with V_G and falls with V_rest, so the
    worst case is: members of G at the top of their band, everything else at the bottom. That is
    exact for intervals, not an approximation. Keys: "position X", "sector S", "asset class C".
    """
    lo: dict[str, Decimal] = {}
    hi: dict[str, Decimal] = {}
    for s, v in exp.values.items():
        p = exp.pricing[s]
        h = stale_haircut(p.age, per_sqrt_day, cap) if p.stale else ZERO
        lo[s], hi[s] = v * (1 - h), v * (1 + h)
    total_lo = sum(lo.values(), ZERO)
    groups: dict[str, list[str]] = {}
    for s in exp.values:
        inst = universe[s]
        groups.setdefault(f"position {s}", []).append(s)
        groups.setdefault(f"sector {inst.sector}", []).append(s)
        groups.setdefault(f"asset class {inst.asset_class.value}", []).append(s)
    worst: dict[str, Decimal] = {}
    for label, members in groups.items():
        g_hi = sum((hi[m] for m in members), ZERO)
        g_lo = sum((lo[m] for m in members), ZERO)
        denom = g_hi + (total_lo - g_lo) + exp.cash
        worst[label] = g_hi / denom if denom > ZERO else Decimal(1)
    all_hi = sum(hi.values(), ZERO) + exp.cash
    worst_cash = exp.cash / all_hi if all_hi > ZERO else ZERO
    return worst, worst_cash
