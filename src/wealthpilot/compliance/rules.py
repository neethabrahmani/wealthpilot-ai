"""Rule framework and order-integrity rules.

A *rule* is a small object with a stable ``code`` and a pure ``evaluate``
method that returns a ``RuleResult``. Rules never modify anything. The gate
runs them in three stages:

1. **Integrity** - is the order well-formed and can it be priced at all?
   (Later stages assume a valid order, so a failure here stops evaluation.)
2. **Suitability** - is this product appropriate for this client?
3. **Compliance limits** - would the portfolio still respect its limits after the trade?

New rules can be added by appending to the rule lists, without changing the gate.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from decimal import Decimal

from wealthpilot.domain import ClientPolicy, Instrument, MarketSnapshot, Order, Portfolio, Side, Universe
from wealthpilot.domain.money import ZERO

from .projection import Exposures, TradeProjection
from .results import RuleResult

MAX_ORDER_QUANTITY = 10**9  # sanity bound against overflowed / garbage quantities


STALE_HOLDINGS_POLICIES = ("fail_closed", "worst_case_band")


@dataclass(frozen=True, slots=True)
class GateConfig:
    fee_bps: Decimal = Decimal("5")
    # Execution price must be from the same day (Decision 2: stale prices are never execution prices).
    max_price_staleness_days: int = 0
    # Valuation of existing holdings may fall back to the last known price (Decision 1), but:
    max_stale_valuation_days: int = 10  # older than this -> no risk-increasing trades at all
    stale_haircut_per_sqrt_day: Decimal = Decimal("0.05")  # price uncertainty band = 5% x sqrt(age)
    max_stale_haircut: Decimal = Decimal("0.50")
    # What may trade while some holding has no fresh quote (its true price is unknown):
    # * "fail_closed" (default): NOTHING trades for that client, buy or sell. Every trade pays a fee,
    #   which lowers NAV and so raises the weight of every other holding; a holding whose true
    #   price is unknown may already be over its cap, so no trade can be proven non-worsening.
    # * "worst_case_band": the Phase 3 behaviour. Buys must be safe within an assumed price band
    #   (5% x sqrt(age)); sells are allowed. Faster to cure breaches, but a price jump beyond the
    #   band can hide a breach that a trade's fee then worsens (see AI audit log, entries 16 and 18).
    stale_holdings_policy: str = "fail_closed"

    def __post_init__(self) -> None:
        if self.stale_holdings_policy not in STALE_HOLDINGS_POLICIES:
            raise ValueError(f"stale_holdings_policy must be one of {STALE_HOLDINGS_POLICIES}")


@dataclass(frozen=True, slots=True)
class RuleContext:
    order: Order
    policy: ClientPolicy
    portfolio: Portfolio
    snapshot: MarketSnapshot
    universe: Universe
    config: GateConfig
    # Filled in once integrity checks have passed:
    instrument: Instrument | None = None
    projection: TradeProjection | None = None
    before: Exposures | None = None
    after: Exposures | None = None


class Rule(ABC):
    code: str = "RULE"
    description: str = ""

    @abstractmethod
    def evaluate(self, ctx: RuleContext) -> RuleResult: ...

    def ok(self, detail: str = "ok") -> RuleResult:
        return RuleResult(self.code, True, detail)

    def fail(self, detail: str) -> RuleResult:
        return RuleResult(self.code, False, detail)


# --------------------------------------------------------------------- integrity


class WellFormedOrder(Rule):
    code = "INT_WELL_FORMED"
    description = "Order fields have the right types and a sane positive integer quantity."

    def evaluate(self, ctx: RuleContext) -> RuleResult:
        o = ctx.order
        if not isinstance(o.order_id, str) or not o.order_id.strip():
            return self.fail(f"invalid order_id {o.order_id!r}")
        if not isinstance(o.client_id, str):
            return self.fail("client_id must be a string")
        if not isinstance(o.symbol, str):
            return self.fail("symbol must be a string")
        if not isinstance(o.side, Side):
            return self.fail(f"invalid side {o.side!r}")
        q = o.quantity
        if isinstance(q, bool) or not isinstance(q, int):
            return self.fail(f"quantity must be an int, got {type(q).__name__}")
        if q <= 0:
            return self.fail(f"quantity must be positive, got {q}")
        if q > MAX_ORDER_QUANTITY:
            return self.fail(f"quantity {q} exceeds sanity bound {MAX_ORDER_QUANTITY}")
        return self.ok()


class ClientMatches(Rule):
    code = "INT_CLIENT_MATCH"
    description = "Order, policy and portfolio all belong to the same client."

    def evaluate(self, ctx: RuleContext) -> RuleResult:
        ids = {ctx.order.client_id, ctx.policy.client_id, ctx.portfolio.client_id}
        if len(ids) != 1:
            return self.fail(f"client mismatch: order={ctx.order.client_id!r} "
                             f"policy={ctx.policy.client_id!r} portfolio={ctx.portfolio.client_id!r}")
        return self.ok()


class TradingNotSuspended(Rule):
    code = "INT_NOT_SUSPENDED"
    description = "The client's account is not suspended from trading."

    def evaluate(self, ctx: RuleContext) -> RuleResult:
        return self.fail("trading suspended for client") if ctx.policy.trading_suspended else self.ok()


class KnownInstrument(Rule):
    code = "INT_KNOWN_INSTRUMENT"
    description = "The symbol exists in the approved instrument universe."

    def evaluate(self, ctx: RuleContext) -> RuleResult:
        if ctx.order.symbol not in ctx.universe:
            return self.fail(f"unknown instrument {ctx.order.symbol!r}")
        return self.ok()


class UsablePrice(Rule):
    code = "INT_PRICE"
    description = "A positive, finite, fresh price exists for the symbol."

    def evaluate(self, ctx: RuleContext) -> RuleResult:
        quote = ctx.snapshot.quotes.get(ctx.order.symbol)
        if quote is None:
            return self.fail("no price quote")
        price = quote.price
        if not isinstance(price, Decimal) or not price.is_finite() or price <= ZERO:
            return self.fail(f"unusable price {price!r}")
        age = ctx.snapshot.day - quote.as_of_day
        if age < 0 or age > ctx.config.max_price_staleness_days:
            return self.fail(f"stale or future-dated price (age {age} days)")
        return self.ok()


INTEGRITY_RULES: tuple[Rule, ...] = (
    WellFormedOrder(), ClientMatches(), TradingNotSuspended(), KnownInstrument(), UsablePrice(),
)
