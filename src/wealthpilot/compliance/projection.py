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
class Exposures:
    """Weights of a holdings state as fractions of NAV."""

    nav: Decimal
    cash_weight: Decimal
    position_weights: Mapping[str, Decimal]
    sector_weights: Mapping[str, Decimal]
    asset_class_weights: Mapping[AssetClass, Decimal]


def exposures(holdings: Holdings, snapshot: MarketSnapshot, universe: Universe) -> Exposures:
    """Value every holding at snapshot prices. Raises ValuationError if impossible.

    Raising (rather than skipping an unpriced holding) is deliberate: if any
    holding cannot be valued, NAV and every weight would be wrong, so the
    caller must fail closed.
    """
    values: dict[str, Decimal] = {}
    for symbol, qty in holdings.positions.items():
        quote = snapshot.quotes.get(symbol)
        if quote is None or not quote.price.is_finite() or quote.price <= ZERO:
            raise ValuationError(f"no usable price for holding {symbol}")
        if symbol not in universe:
            raise ValuationError(f"holding {symbol} is not in the instrument universe")
        values[symbol] = quote.price * qty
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
    )
