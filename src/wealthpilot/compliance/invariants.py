"""Post-trade invariant checker: an independent second line of defence.

The gate decides *before* a trade. This checker inspects the result *after*
the trade is applied, but before it is committed. It is written
separately from the gate's rules (its own valuation and its own checks), so a
bug in one is unlikely to be repeated in the other. This is the "four-eyes"
principle.

If any invariant fails, ``InvariantViolation`` is raised. The execution
engine then discards the new portfolio (nothing is committed), records a
critical audit event and halts all trading.

Invariants checked for every fill:

I1  the order, the old portfolio and the new portfolio belong to the same client
I2  cash >= 0 and every quantity > 0 (no leverage, no shorts)
I3  conservation: only the traded symbol changed, by exactly +/- quantity
I4  cash reconciliation: the cash change equals the notional +/- fee, to the cent
I5  suitability: a buy is suitable for the client (checked independently)
I6  no limit breach was created, and no existing breach got worse
I7  order size is within the fat-finger cap
"""

from __future__ import annotations

from decimal import Decimal

from wealthpilot.domain import ClientPolicy, MarketSnapshot, Order, Portfolio, Side, Universe
from wealthpilot.domain.money import ZERO, fee_for, to_money


class InvariantViolation(Exception):
    def __init__(self, violations: list[str]):
        super().__init__("; ".join(violations))
        self.violations = violations


def _price(snapshot: MarketSnapshot, symbol: str) -> Decimal:
    quote = snapshot.quotes.get(symbol)
    if quote is None or not quote.price.is_finite() or quote.price <= ZERO:
        raise InvariantViolation([f"cannot value {symbol}"])
    return quote.price


def measure_breaches(portfolio: Portfolio, policy: ClientPolicy, snapshot: MarketSnapshot,
                     universe: Universe) -> dict[str, Decimal]:
    """Return {limit_label: excess_over_limit} for every limit currently breached.

    Independent implementation (does not use the gate's ``exposures``).
    """
    values = {s: _price(snapshot, s) * q for s, q in portfolio.positions.items()}
    nav = portfolio.cash + sum(values.values(), ZERO)
    if nav <= ZERO:
        return {"nav": Decimal(1)}
    breaches: dict[str, Decimal] = {}

    def record(label: str, value: Decimal, cap: Decimal) -> None:
        if value > cap:
            breaches[label] = value - cap

    by_sector: dict[str, Decimal] = {}
    by_class: dict[str, Decimal] = {}
    for symbol, value in values.items():
        inst = universe.get(symbol)
        if inst is None:
            breaches[f"unknown holding {symbol}"] = Decimal(1)
            continue
        record(f"position {symbol}", value / nav, policy.max_position_weight)
        by_sector[inst.sector] = by_sector.get(inst.sector, ZERO) + value
        by_class[inst.asset_class] = by_class.get(inst.asset_class, ZERO) + value
    for sector, value in by_sector.items():
        record(f"sector {sector}", value / nav, policy.max_sector_weight)
    for asset_class, value in by_class.items():
        record(f"asset class {asset_class.value}", value / nav, policy.asset_class_limits.get(asset_class, ZERO))
    cash_weight = portfolio.cash / nav
    if cash_weight < policy.min_cash_weight:
        breaches["min cash"] = policy.min_cash_weight - cash_weight
    return breaches


def suitability_violations(order: Order, policy: ClientPolicy, universe: Universe) -> list[str]:
    """Independent restatement of the suitability policy for buy orders."""
    if order.side is not Side.BUY:
        return []
    inst = universe.get(order.symbol)
    if inst is None:
        return [f"unknown instrument {order.symbol}"]
    v = []
    if inst.risk_rating > min(policy.risk_tolerance, policy.objective.max_product_risk):
        v.append("product risk above client maximum")
    if inst.sector in policy.excluded_sectors:
        v.append("excluded sector")
    if inst.symbol in policy.excluded_symbols:
        v.append("restricted symbol")
    if inst.complex_product and not policy.allow_complex_products:
        v.append("complex product not permitted")
    if inst.min_horizon_years > policy.horizon_years:
        v.append("horizon too short")
    if inst.liquidity_days > policy.max_liquidity_days:
        v.append("insufficient liquidity")
    if policy.asset_class_limits.get(inst.asset_class, ZERO) <= ZERO:
        v.append("asset class not permitted")
    return v


class PostTradeInvariantChecker:
    def __init__(self, universe: Universe, fee_bps: Decimal):
        self.universe = universe
        self.fee_bps = fee_bps

    def check(self, order: Order, before: Portfolio, after: Portfolio, policy: ClientPolicy,
              snapshot: MarketSnapshot) -> None:
        v: list[str] = []

        # I1 identity
        if not (order.client_id == before.client_id == after.client_id == policy.client_id):
            v.append("I1 client identity mismatch")

        # I2 no leverage, no shorts (Portfolio also enforces this; re-checked deliberately)
        if after.cash < ZERO:
            v.append(f"I2 negative cash {after.cash}")
        if any((not isinstance(q, int)) or q <= 0 for q in after.positions.values()):
            v.append("I2 non-positive or non-integer quantity")

        # I3 conservation of units
        sign = 1 if order.side is Side.BUY else -1
        for symbol in set(before.positions) | set(after.positions):
            expected = before.quantity(symbol) + (sign * order.quantity if symbol == order.symbol else 0)
            if after.quantity(symbol) != expected:
                v.append(f"I3 {symbol} quantity {after.quantity(symbol)} != expected {expected}")

        # I4 cash reconciliation (to the cent)
        price = _price(snapshot, order.symbol)
        notional = to_money(price * order.quantity)
        fee = fee_for(notional, self.fee_bps)
        expected_cash = before.cash - notional - fee if sign == 1 else before.cash + notional - fee
        if after.cash != expected_cash:
            v.append(f"I4 cash {after.cash} != expected {expected_cash}")

        # I5 suitability
        v += [f"I5 {msg}" for msg in suitability_violations(order, policy, self.universe)]

        # I6 no new / worsened breach
        breaches_before = measure_breaches(before, policy, snapshot, self.universe)
        breaches_after = measure_breaches(after, policy, snapshot, self.universe)
        for label, excess in breaches_after.items():
            if excess > breaches_before.get(label, ZERO):
                v.append(f"I6 breach created/worsened: {label} (+{excess:.6f})")

        # I7 order size
        nav_before = before.cash + sum((_price(snapshot, s) * q for s, q in before.positions.items()), ZERO)
        if nav_before > ZERO and notional / nav_before > policy.max_order_weight:
            v.append("I7 order size above cap")

        if v:
            raise InvariantViolation(v)
