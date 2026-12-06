"""Hypothesis strategies: random clients, prices, portfolios and (adversarial) order streams."""

from __future__ import annotations

from decimal import Decimal

from hypothesis import strategies as st

from factories import UNIVERSE
from wealthpilot.domain import AssetClass, ClientPolicy, Objective, Order, Portfolio, RiskLevel, Side

SYMBOLS = sorted(UNIVERSE)
SECTORS = sorted({i.sector for i in UNIVERSE.values()})
CID = "C001"

weights = st.integers(0, 100).map(lambda n: Decimal(n) / 100)
positive_weights = st.integers(1, 100).map(lambda n: Decimal(n) / 100)
prices = st.integers(1, 1_000_000).map(lambda c: Decimal(c) / 100)  # 0.01 .. 10,000.00


@st.composite
def policies(draw, client_id: str = CID) -> ClientPolicy:
    classes = draw(st.lists(st.sampled_from(list(AssetClass)), unique=True))
    return ClientPolicy(
        client_id=client_id,
        risk_tolerance=draw(st.sampled_from(list(RiskLevel))),
        objective=draw(st.sampled_from(list(Objective))),
        horizon_years=draw(st.integers(0, 30)),
        asset_class_limits={c: draw(weights) for c in classes},
        max_position_weight=draw(weights),
        max_sector_weight=draw(weights),
        min_cash_weight=draw(st.integers(0, 30).map(lambda n: Decimal(n) / 100)),
        max_order_weight=draw(positive_weights),
        max_liquidity_days=draw(st.integers(0, 120)),
        allow_complex_products=draw(st.booleans()),
        excluded_sectors=frozenset(draw(st.lists(st.sampled_from(SECTORS), max_size=3))),
        excluded_symbols=frozenset(draw(st.lists(st.sampled_from(SYMBOLS), max_size=3))),
        trading_suspended=draw(st.integers(0, 19)) == 0,  # ~5% of clients suspended
    )


@st.composite
def price_maps(draw) -> dict[str, Decimal]:
    return {s: draw(prices) for s in SYMBOLS}


@st.composite
def portfolios(draw, client_id: str = CID) -> Portfolio:
    """Starting portfolios may already violate limits (passive breaches)."""
    cash = Decimal(draw(st.integers(0, 10_000_000_00))) / 100
    positions = draw(st.dictionaries(st.sampled_from(SYMBOLS), st.integers(1, 5_000), max_size=6))
    if cash == 0 and not positions:
        cash = Decimal("1000.00")
    return Portfolio(client_id, cash, positions)


@st.composite
def order_specs(draw):
    """(symbol, side, sizing) - sizing is resolved against NAV at submit time.

    Most orders are sized as a small fraction of NAV so that a meaningful
    share is approvable; the rest are adversarial (huge, zero, negative,
    wrong types, unknown symbols, other clients).
    """
    kind = draw(st.sampled_from(["fraction"] * 6 + ["raw", "garbage"]))
    symbol = draw(st.sampled_from(SYMBOLS + ["ZZZZ"])) if kind != "fraction" else draw(st.sampled_from(SYMBOLS))
    side = draw(st.sampled_from(list(Side)))
    if kind == "fraction":
        return ("fraction", symbol, side, draw(st.integers(1, 300)))  # basis points of NAV x 10
    if kind == "raw":
        return ("raw", symbol, side, draw(st.one_of(st.integers(-10, 10**13), st.just(0))))
    garbage = draw(st.sampled_from([
        ("qty", 1.5), ("qty", True), ("qty", "10"), ("qty", None), ("side", "BUY"), ("side", None),
        ("client", "C999"), ("client", None), ("symbol", None), ("symbol", "blue"), ("order_id", ""),
    ]))
    return ("garbage", symbol, side, garbage)


def build_order(spec, order_id: str, nav: Decimal, price_of) -> Order:
    kind, symbol, side, arg = spec
    if kind == "fraction":
        price = price_of(symbol)
        qty = max(1, int((nav * Decimal(arg) / Decimal(10_000)) / price)) if price and price > 0 else 1
        return Order(order_id, CID, symbol, side, qty)
    if kind == "raw":
        return Order(order_id, CID, symbol, side, arg)
    field, value = arg
    fields = dict(order_id=order_id, client_id=CID, symbol=symbol, side=side, quantity=10)
    fields[{"qty": "quantity", "client": "client_id"}.get(field, field)] = value
    return Order(**fields)


@st.composite
def realistic_policies(draw, client_id: str = CID) -> ClientPolicy:
    """Plausible, not-too-restrictive policies so that many orders are approvable.

    Without this, random policies reject almost everything and the "no bad
    trade executes" property would be proven vacuously.
    """
    pct = lambda lo, hi: st.integers(lo, hi).map(lambda n: Decimal(n) / 100)  # noqa: E731
    return ClientPolicy(
        client_id=client_id,
        risk_tolerance=draw(st.sampled_from([RiskLevel.MODERATE, RiskLevel.MODERATELY_AGGRESSIVE, RiskLevel.AGGRESSIVE])),
        objective=draw(st.sampled_from([Objective.BALANCED, Objective.GROWTH, Objective.AGGRESSIVE_GROWTH, Objective.INCOME])),
        horizon_years=draw(st.integers(3, 30)),
        asset_class_limits={c: draw(pct(20, 100)) for c in AssetClass},
        max_position_weight=draw(pct(5, 50)),
        max_sector_weight=draw(pct(15, 100)),
        min_cash_weight=draw(pct(0, 10)),
        max_order_weight=draw(pct(5, 50)),
        max_liquidity_days=draw(st.integers(1, 120)),
        allow_complex_products=draw(st.booleans()),
        excluded_sectors=frozenset(draw(st.lists(st.sampled_from(SECTORS), max_size=1))),
        excluded_symbols=frozenset(draw(st.lists(st.sampled_from(SYMBOLS), max_size=1))),
    )


@st.composite
def mostly_cash_portfolios(draw, client_id: str = CID) -> Portfolio:
    cash = Decimal(draw(st.integers(10_000_00, 10_000_000_00))) / 100
    positions = draw(st.dictionaries(st.sampled_from(SYMBOLS), st.integers(1, 20), max_size=3))
    return Portfolio(client_id, cash, positions)
