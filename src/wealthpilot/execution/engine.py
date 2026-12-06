"""Execution engine: the *only* component allowed to change a portfolio.

Life of an order (``submit``):

1. Refuse if the engine is halted, the order id was already seen (no
   double fills), the submitting agent is not authorised for the order's
   client, or the client is unknown.
2. Ask the ``PreTradeGate`` for a decision and audit it.
3. Rejected: stop. Nothing changes.
4. Approved: check the approval token is genuine and still matches the
   current portfolio, then build the new portfolio.
5. Run the independent ``PostTradeInvariantChecker`` on (old, new).
   On a violation: discard the new portfolio, audit it and **halt**
   (a kill switch: something is wrong with the system itself).
6. Audit the fill, then commit by swapping in the new immutable portfolio.

Any unexpected exception at any step means the order is rejected and the
portfolio is unchanged (fail closed). The commit is a single dictionary
assignment and the last step, so a trade is either fully applied or not
applied at all.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from wealthpilot.audit import AuditTrail
from wealthpilot.compliance import GateConfig, InvariantViolation, PostTradeInvariantChecker, PreTradeGate
from wealthpilot.domain import ClientPolicy, ExecutionStatus, MarketSnapshot, Order, Portfolio, Side, Universe


@dataclass(frozen=True, slots=True)
class Fill:
    order_id: str
    client_id: str
    symbol: str
    side: Side
    quantity: int
    price: Decimal
    notional: Decimal
    fee: Decimal
    day: int


@dataclass(frozen=True, slots=True)
class ExecutionReport:
    order_id: object
    status: ExecutionStatus
    reasons: tuple[str, ...] = ()
    fill: Fill | None = None

    @property
    def filled(self) -> bool:
        return self.status is ExecutionStatus.FILLED


@dataclass
class _Account:
    policy: ClientPolicy
    portfolio: Portfolio
    fills: list[Fill] = field(default_factory=list)


class ExecutionEngine:
    def __init__(self, universe: Universe, gate: PreTradeGate | None = None,
                 audit: AuditTrail | None = None, config: GateConfig | None = None) -> None:
        self.universe = universe
        self.gate = gate or PreTradeGate(universe, config)
        self.audit = audit if audit is not None else AuditTrail()
        self.checker = PostTradeInvariantChecker(universe, self.gate.config.fee_bps)
        self._accounts: dict[str, _Account] = {}
        self._seen_order_ids: set[str] = set()
        self._halted: str | None = None

    # ----------------------------------------------------------------- setup

    def register_client(self, policy: ClientPolicy, portfolio: Portfolio, day: int = 0) -> None:
        if policy.client_id != portfolio.client_id:
            raise ValueError("policy and portfolio client ids differ")
        if policy.client_id in self._accounts:
            raise ValueError(f"client {policy.client_id} already registered")
        self._accounts[policy.client_id] = _Account(policy, portfolio)
        self.audit.append("CLIENT_REGISTERED", {"policy": policy, "portfolio": portfolio}, day)

    def update_policy(self, policy: ClientPolicy, day: int = 0) -> None:
        """E.g. a client's risk profile is downgraded. Existing holdings are kept."""
        self._accounts[policy.client_id].policy = policy
        self.audit.append("POLICY_UPDATED", {"policy": policy}, day)

    def update_universe(self, universe: Universe, day: int = 0) -> None:
        """Swap in today's instrument attributes (e.g. liquidity stressed by a liquidity shock).

        Gate and post-trade checker always see the same universe. Rules are unchanged, so
        this can only make suitability stricter or looser according to market facts.
        """
        changed = {s: i.liquidity_days for s, i in universe.items()
                   if s not in self.universe or self.universe[s] != i}
        removed = sorted(set(self.universe) - set(universe))
        self.universe = universe
        self.gate.universe = universe
        self.checker.universe = universe
        if changed or removed:
            self.audit.append("UNIVERSE_UPDATED", {"liquidity_days": changed, "removed": removed}, day)

    # ----------------------------------------------------------------- queries

    def portfolio(self, client_id: str) -> Portfolio:
        return self._accounts[client_id].portfolio

    def policy(self, client_id: str) -> ClientPolicy:
        return self._accounts[client_id].policy

    def fills(self, client_id: str) -> tuple[Fill, ...]:
        return tuple(self._accounts[client_id].fills)

    @property
    def client_ids(self) -> tuple[str, ...]:
        return tuple(self._accounts)

    @property
    def halted(self) -> bool:
        return self._halted is not None

    # ----------------------------------------------------------------- submit

    def submit(self, order: Order, snapshot: MarketSnapshot, *, acting_for: str | None = None) -> ExecutionReport:
        """Submit an order. ``acting_for`` is the client the submitting agent is authorised for;
        if given, orders for any other client are refused (an agent cannot touch other accounts)."""
        day = snapshot.day if isinstance(getattr(snapshot, "day", None), int) else -1
        try:
            return self._submit(order, snapshot, day, acting_for)
        except InvariantViolation as exc:
            self._halted = str(exc)
            self.audit.append("INVARIANT_VIOLATION", {"order": order, "violations": exc.violations}, day)
            return ExecutionReport(getattr(order, "order_id", None), ExecutionStatus.HALTED, tuple(exc.violations))
        except Exception as exc:  # fail closed: nothing was committed
            self.audit.append("ORDER_ERROR", {"order": order, "error": repr(exc)}, day)
            return ExecutionReport(getattr(order, "order_id", None), ExecutionStatus.REJECTED, (f"ENGINE_ERROR: {exc!r}",))

    def _reject(self, order: Order, reason: str, day: int) -> ExecutionReport:
        self.audit.append("ORDER_REJECTED", {"order": order, "reasons": [reason]}, day)
        return ExecutionReport(order.order_id, ExecutionStatus.REJECTED, (reason,))

    def _submit(self, order: Order, snapshot: MarketSnapshot, day: int, acting_for: str | None) -> ExecutionReport:
        if self._halted is not None:
            return self._reject(order, f"ENGINE_HALTED: {self._halted}", day)
        if not isinstance(order.order_id, str) or not order.order_id:
            return self._reject(order, "INVALID_ORDER_ID", day)
        if order.order_id in self._seen_order_ids:
            return self._reject(order, "DUPLICATE_ORDER_ID", day)
        self._seen_order_ids.add(order.order_id)  # ids are single-use, even if rejected
        if acting_for is not None and order.client_id != acting_for:
            return self._reject(order, "UNAUTHORIZED_CLIENT", day)
        account = self._accounts.get(order.client_id) if isinstance(order.client_id, str) else None
        if account is None:
            return self._reject(order, "UNKNOWN_CLIENT", day)

        before, policy = account.portfolio, account.policy
        decision = self.gate.evaluate(order, policy, before, snapshot)
        self.audit.append("DECISION", {
            "order": order, "verdict": decision.verdict,
            "results": [{"rule": r.rule, "passed": r.passed, "detail": r.detail} for r in decision.results],
        }, day)
        if not decision.approved:
            return ExecutionReport(order.order_id, ExecutionStatus.REJECTED, decision.reasons)

        if not self.gate.verify(decision, before, policy, snapshot):
            return self._reject(order, "APPROVAL_TOKEN_INVALID", day)

        proj = decision.projection
        after = Portfolio(before.client_id, proj.after.cash, proj.after.positions)
        self.checker.check(order, before, after, policy, snapshot)  # raises InvariantViolation

        fill = Fill(order.order_id, order.client_id, order.symbol, order.side, order.quantity,
                    proj.price, proj.notional, proj.fee, day)
        self.audit.append("FILL", {"fill": fill, "cash_after": after.cash}, day)
        account.portfolio = after  # commit (single assignment)
        account.fills.append(fill)
        return ExecutionReport(order.order_id, ExecutionStatus.FILLED, (), fill)
