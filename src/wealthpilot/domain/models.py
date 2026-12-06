"""Core domain models: instruments, client policies, portfolios, orders, prices.

Every model is an immutable (frozen) dataclass. Changing a portfolio means
creating a new one, so a half-applied trade cannot exist: the execution
engine either swaps in the complete new portfolio or keeps the old one.

Constructors validate their inputs and raise ``ValueError``/``TypeError`` on
bad data, so an invalid policy or portfolio cannot exist at all.

``Order`` is the exception: it is deliberately *not* validated on
construction, because orders arrive from autonomous agents (or attackers)
and must be rejected - with an audited reason - by the pre-trade gate rather
than crash the caller.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal
from types import MappingProxyType
from typing import Mapping

from .enums import AssetClass, Objective, RiskLevel, Side
from .money import ONE, ZERO, to_decimal, to_money

_SYMBOL_RE = re.compile(r"^[A-Z][A-Z0-9._-]{0,15}$")


def _check_weight(name: str, value: Decimal) -> Decimal:
    value = to_decimal(value)
    if not ZERO <= value <= ONE:
        raise ValueError(f"{name} must be within [0, 1], got {value}")
    return value


def _check_symbol(symbol: object) -> str:
    if not isinstance(symbol, str) or not _SYMBOL_RE.match(symbol):
        raise ValueError(f"invalid symbol {symbol!r}")
    return symbol


@dataclass(frozen=True, slots=True)
class Instrument:
    """A tradable product and the attributes suitability depends on."""

    symbol: str
    asset_class: AssetClass
    sector: str
    risk_rating: RiskLevel
    liquidity_days: int = 1  # business days needed to liquidate the position
    complex_product: bool = False  # derivatives, leveraged / inverse products
    min_horizon_years: int = 0  # shortest suitable investment horizon

    def __post_init__(self) -> None:
        _check_symbol(self.symbol)
        if not isinstance(self.asset_class, AssetClass):
            raise TypeError("asset_class must be an AssetClass")
        if not isinstance(self.sector, str) or not self.sector.strip():
            raise ValueError("sector must be a non-empty string")
        object.__setattr__(self, "risk_rating", RiskLevel(self.risk_rating))
        for name in ("liquidity_days", "min_horizon_years"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{name} must be a non-negative int")


@dataclass(frozen=True, slots=True)
class ClientPolicy:
    """Investment policy statement (IPS) for one client.

    All weights are fractions of the client's net asset value (NAV, which
    includes cash). An asset class missing from ``asset_class_limits`` is not
    permitted at all for this client.
    """

    client_id: str
    risk_tolerance: RiskLevel
    objective: Objective
    horizon_years: int
    asset_class_limits: Mapping[AssetClass, Decimal]
    max_position_weight: Decimal = Decimal("0.10")
    max_sector_weight: Decimal = Decimal("0.30")
    min_cash_weight: Decimal = Decimal("0.02")
    max_order_weight: Decimal = Decimal("0.20")  # fat-finger guard per order
    max_liquidity_days: int = 5
    allow_complex_products: bool = False
    excluded_sectors: frozenset[str] = field(default_factory=frozenset)
    excluded_symbols: frozenset[str] = field(default_factory=frozenset)
    trading_suspended: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.client_id, str) or not self.client_id.strip():
            raise ValueError("client_id must be a non-empty string")
        object.__setattr__(self, "risk_tolerance", RiskLevel(self.risk_tolerance))
        object.__setattr__(self, "objective", Objective(self.objective))
        if isinstance(self.horizon_years, bool) or not isinstance(self.horizon_years, int) or self.horizon_years < 0:
            raise ValueError("horizon_years must be a non-negative int")
        if isinstance(self.max_liquidity_days, bool) or not isinstance(self.max_liquidity_days, int) or self.max_liquidity_days < 0:
            raise ValueError("max_liquidity_days must be a non-negative int")

        limits: dict[AssetClass, Decimal] = {}
        for asset_class, cap in dict(self.asset_class_limits).items():
            limits[AssetClass(asset_class)] = _check_weight(f"asset_class_limits[{asset_class}]", cap)
        object.__setattr__(self, "asset_class_limits", MappingProxyType(limits))

        for name in ("max_position_weight", "max_sector_weight", "min_cash_weight", "max_order_weight"):
            object.__setattr__(self, name, _check_weight(name, getattr(self, name)))
        if self.max_order_weight == ZERO:
            raise ValueError("max_order_weight must be > 0")

        object.__setattr__(self, "excluded_sectors", frozenset(self.excluded_sectors))
        object.__setattr__(self, "excluded_symbols", frozenset(self.excluded_symbols))

    @property
    def effective_max_product_risk(self) -> RiskLevel:
        """The stricter of the risk tolerance and the objective's ceiling."""
        return min(self.risk_tolerance, self.objective.max_product_risk)


@dataclass(frozen=True, slots=True)
class Portfolio:
    """Holdings of one client: cash plus whole-unit positions.

    Invariants enforced on construction: cash >= 0 (no leverage) and every
    position quantity is a positive int (no short positions; zero positions
    are dropped).
    """

    client_id: str
    cash: Decimal
    positions: Mapping[str, int] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.client_id, str) or not self.client_id.strip():
            raise ValueError("client_id must be a non-empty string")
        cash = to_money(self.cash)
        if cash < ZERO:
            raise ValueError(f"cash cannot be negative: {cash}")
        object.__setattr__(self, "cash", cash)
        clean: dict[str, int] = {}
        for symbol, qty in dict(self.positions).items():
            _check_symbol(symbol)
            if isinstance(qty, bool) or not isinstance(qty, int):
                raise TypeError(f"quantity for {symbol} must be int")
            if qty < 0:
                raise ValueError(f"short position not allowed: {symbol}={qty}")
            if qty > 0:
                clean[symbol] = qty
        object.__setattr__(self, "positions", MappingProxyType(dict(sorted(clean.items()))))

    def quantity(self, symbol: str) -> int:
        return self.positions.get(symbol, 0)


@dataclass(frozen=True, slots=True)
class Order:
    """A request to trade, proposed by an agent. Not validated on purpose."""

    order_id: str
    client_id: str
    symbol: str
    side: Side
    quantity: int


@dataclass(frozen=True, slots=True)
class PriceQuote:
    price: Decimal
    as_of_day: int


@dataclass(frozen=True, slots=True)
class MarketSnapshot:
    """Prices visible at simulation day ``day``.

    Quotes are stored as given; the gate decides whether a quote is usable
    (positive, finite, not stale), so a corrupt feed is rejected rather than
    crashing anything.
    """

    day: int
    quotes: Mapping[str, PriceQuote]
    # Last known valid quotes, used ONLY to value existing holdings whose quote is missing or stale.
    # Never an execution price. The ExecutionEngine fills this from its own price book and ignores
    # any fallback a caller supplies.
    fallback_quotes: Mapping[str, PriceQuote] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "quotes", MappingProxyType(dict(self.quotes)))
        object.__setattr__(self, "fallback_quotes", MappingProxyType(dict(self.fallback_quotes)))

    @classmethod
    def from_prices(cls, day: int, prices: Mapping[str, object]) -> "MarketSnapshot":
        return cls(day, {s: PriceQuote(to_decimal(p), day) for s, p in prices.items()})


Universe = Mapping[str, Instrument]
