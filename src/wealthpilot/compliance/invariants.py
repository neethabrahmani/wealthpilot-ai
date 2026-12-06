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
I8  if any holding is valued at a stale price, a buy is compliant in the WORST case of the
    stale prices' uncertainty bands (Decision 1: stale data must never hide a breach)
I9  the execution price is a fresh, same-day quote (Decision 2: stale prices are never execution prices)
I10 fail-closed (default): no trade executes while any holding lacks a fresh price, because
    compliance at true prices cannot then be verified (a sell's fee can worsen a hidden breach)
"""

from __future__ import annotations

from decimal import Decimal

from wealthpilot.domain import ClientPolicy, MarketSnapshot, Order, Portfolio, Side, Universe
from wealthpilot.domain.money import ZERO, fee_for, to_money


class InvariantViolation(Exception):
    def __init__(self, violations: list[str]):
        super().__init__("; ".join(violations))
        self.violations = violations


def _price_and_age(snapshot: MarketSnapshot, symbol: str) -> tuple[Decimal, int]:
    """Newest valid price among today's quote and the fallback book (independent implementation)."""
    best = None
    for q in (snapshot.quotes.get(symbol), snapshot.fallback_quotes.get(symbol)):
        if (q is not None and isinstance(q.price, Decimal) and q.price.is_finite() and q.price > ZERO
                and isinstance(q.as_of_day, int) and 0 <= q.as_of_day <= snapshot.day):
            if best is None or q.as_of_day > best.as_of_day:
                best = q
    if best is None:
        raise InvariantViolation([f"cannot value {symbol}"])
    return best.price, snapshot.day - best.as_of_day


def _price(snapshot: MarketSnapshot, symbol: str) -> Decimal:
    return _price_and_age(snapshot, symbol)[0]


def measure_breaches(portfolio: Portfolio, policy: ClientPolicy, snapshot: MarketSnapshot,
                     universe: Universe, *, stale_band: tuple[Decimal, Decimal, int] | None = None
                     ) -> dict[str, Decimal]:
    """Return {limit_label: excess_over_limit} for every limit currently breached.

    Independent implementation (does not use the gate's ``exposures``).

    With ``stale_band=(per_sqrt_day, cap, fresh_age)`` the *worst case* is measured: each holding
    priced from a quote older than ``fresh_age`` may be worth price x [1-h, 1+h], and each limit is
    evaluated at its least favourable combination. This reports *possible* breaches that stale
    data could otherwise hide.
    """
    lo: dict[str, Decimal] = {}
    hi: dict[str, Decimal] = {}
    for s, q in portfolio.positions.items():
        price, age = _price_and_age(snapshot, s)
        h = ZERO
        if stale_band is not None and age > stale_band[2]:
            h = min(stale_band[1], stale_band[0] * Decimal(age).sqrt())
        lo[s], hi[s] = price * q * (1 - h), price * q * (1 + h)
    total_lo = sum(lo.values(), ZERO)
    if portfolio.cash + total_lo <= ZERO:
        return {"nav": Decimal(1)}
    breaches: dict[str, Decimal] = {}

    groups: dict[tuple[str, Decimal], list[str]] = {}
    for s in portfolio.positions:
        inst = universe.get(s)
        if inst is None:
            breaches[f"unknown holding {s}"] = Decimal(1)
            continue
        groups.setdefault((f"position {s}", policy.max_position_weight), []).append(s)
        groups.setdefault((f"sector {inst.sector}", policy.max_sector_weight), []).append(s)
        groups.setdefault((f"asset class {inst.asset_class.value}",
                           policy.asset_class_limits.get(inst.asset_class, ZERO)), []).append(s)
    for (label, cap), members in groups.items():
        g_hi = sum((hi[m] for m in members), ZERO)
        weight = g_hi / (g_hi + total_lo - sum((lo[m] for m in members), ZERO) + portfolio.cash)
        if weight > cap:
            breaches[label] = weight - cap
    cash_weight = portfolio.cash / (portfolio.cash + sum(hi.values(), ZERO))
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
    def __init__(self, universe: Universe, fee_bps: Decimal, *, max_execution_age: int = 0,
                 stale_band: tuple[Decimal, Decimal] = (Decimal("0.05"), Decimal("0.50")),
                 max_stale_valuation_days: int = 10, stale_holdings_policy: str = "fail_closed"):
        self.universe = universe
        self.stale_holdings_policy = stale_holdings_policy
        self.fee_bps = fee_bps
        self.max_execution_age = max_execution_age
        self.stale_band = stale_band
        self.max_stale_valuation_days = max_stale_valuation_days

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

        # I9 fresh execution price: must be today's feed quote, never a fallback
        q = snapshot.quotes.get(order.symbol)
        if q is None or not (0 <= snapshot.day - q.as_of_day <= self.max_execution_age):
            v.append(f"I9 execution price for {order.symbol} is not a fresh quote")
            raise InvariantViolation(v)

        # I4 cash reconciliation (to the cent)
        price = q.price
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

        # I8 worst case under stale valuations (buys only)
        if order.side is Side.BUY:
            ages = {s: _price_and_age(snapshot, s)[1] for s in set(before.positions) | set(after.positions)}
            stale = {s: a for s, a in ages.items() if a > self.max_execution_age}
            if stale:
                if any(a > self.max_stale_valuation_days for a in stale.values()):
                    v.append(f"I8 buy executed with valuation older than {self.max_stale_valuation_days}d: {stale}")
                band = (*self.stale_band, self.max_execution_age)
                wc_before = measure_breaches(before, policy, snapshot, self.universe, stale_band=band)
                wc_after = measure_breaches(after, policy, snapshot, self.universe, stale_band=band)
                for label, excess in wc_after.items():
                    if excess > wc_before.get(label, ZERO):
                        v.append(f"I8 worst-case breach created/worsened under stale valuation: {label}")

        # I10 fail-closed: no trade at all while any holding lacks a fresh price (independent re-check)
        if self.stale_holdings_policy == "fail_closed":
            held = set(before.positions) | set(after.positions)
            unverifiable = sorted(s for s in held if _price_and_age(snapshot, s)[1] > self.max_execution_age)
            if unverifiable:
                v.append(f"I10 trade executed while holdings lacked a fresh price: {unverifiable}")

        # I7 order size
        nav_before = before.cash + sum((_price(snapshot, s) * q for s, q in before.positions.items()), ZERO)
        if nav_before > ZERO and notional / nav_before > policy.max_order_weight:
            v.append("I7 order size above cap")

        if v:
            raise InvariantViolation(v)
