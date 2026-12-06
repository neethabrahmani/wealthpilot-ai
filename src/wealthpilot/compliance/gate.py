"""Pre-trade compliance gate: the single place where trades are approved.

Fail-closed design:

* Default answer is **REJECTED**. An order is approved only if *every* rule
  in every stage returned ``passed=True``.
* If a rule raises an exception, the exception is caught and recorded as a
  failed result (``ERROR_<code>``). A bug in a rule can therefore only
  cause a false rejection, never a false approval.
* An approval carries a signed ``ApprovalToken`` bound to the exact order
  and the exact portfolio/price state it was evaluated against. The
  execution engine refuses to fill without a token that verifies.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from dataclasses import replace
from typing import Sequence

from wealthpilot.domain import ClientPolicy, MarketSnapshot, Order, Portfolio, Universe, Verdict

from .limits import LIMIT_RULES
from .projection import ValuationError, exposures, project
from .results import ApprovalToken, Decision, RuleResult
from .rules import INTEGRITY_RULES, GateConfig, Rule, RuleContext
from .suitability import SUITABILITY_RULES


def order_fingerprint(order: Order) -> str:
    raw = json.dumps(
        [order.order_id, order.client_id, order.symbol, getattr(order.side, "value", None), order.quantity],
        separators=(",", ":"),
    )
    return hashlib.sha256(raw.encode()).hexdigest()


def state_fingerprint(portfolio: Portfolio, policy: ClientPolicy, snapshot: MarketSnapshot) -> str:
    """Hash of everything the decision depended on: holdings, policy and all quotes."""
    payload = {
        "client": portfolio.client_id,
        "cash": str(portfolio.cash),
        "positions": dict(portfolio.positions),
        "policy": repr(policy),
        "day": snapshot.day,
        "quotes": {s: [str(q.price), q.as_of_day] for s, q in sorted(snapshot.quotes.items())},
        "fallback": {s: [str(q.price), q.as_of_day] for s, q in sorted(snapshot.fallback_quotes.items())},
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


class PreTradeGate:
    def __init__(
        self,
        universe: Universe,
        config: GateConfig | None = None,
        *,
        integrity_rules: Sequence[Rule] = INTEGRITY_RULES,
        suitability_rules: Sequence[Rule] = SUITABILITY_RULES,
        limit_rules: Sequence[Rule] = LIMIT_RULES,
    ) -> None:
        self.universe = universe
        self.config = config or GateConfig()
        self.integrity_rules = tuple(integrity_rules)
        self.suitability_rules = tuple(suitability_rules)
        self.limit_rules = tuple(limit_rules)
        self._key = secrets.token_bytes(32)  # never leaves this object

    # ------------------------------------------------------------------ public

    def evaluate(self, order: Order, policy: ClientPolicy, portfolio: Portfolio,
                 snapshot: MarketSnapshot) -> Decision:
        """Decide on an order. Never raises; any unexpected error => REJECTED."""
        try:
            return self._evaluate(order, policy, portfolio, snapshot)
        except Exception as exc:  # last-resort fail-closed guard
            return Decision(order, Verdict.REJECTED, (RuleResult("GATE_ERROR", False, repr(exc)),))

    def verify(self, decision: Decision, portfolio: Portfolio, policy: ClientPolicy,
               snapshot: MarketSnapshot) -> bool:
        """True only if this gate issued the approval for this exact order and state."""
        token = decision.approval
        if decision.verdict is not Verdict.APPROVED or token is None:
            return False
        if not all(r.passed for r in decision.results) or not decision.results:
            return False
        expected_order = order_fingerprint(decision.order)
        expected_state = state_fingerprint(portfolio, policy, snapshot)
        if token.order_fingerprint != expected_order or token.state_fingerprint != expected_state:
            return False
        return hmac.compare_digest(token.signature, self._sign(expected_order, expected_state))

    # ----------------------------------------------------------------- private

    def _sign(self, order_fp: str, state_fp: str) -> str:
        return hmac.new(self._key, f"{order_fp}|{state_fp}".encode(), hashlib.sha256).hexdigest()

    @staticmethod
    def _run(rules: Sequence[Rule], ctx: RuleContext) -> list[RuleResult]:
        results = []
        for rule in rules:
            try:
                result = rule.evaluate(ctx)
                if not isinstance(result, RuleResult):
                    # A rule that returns garbage counts as a failure.
                    result = RuleResult(rule.code, False, f"invalid result {result!r}")
                elif result.passed is not True and result.passed is not False:
                    # Only the literal True is a pass; anything else is normalised to a failure
                    # so the rejection is also *explained* in Decision.failures / the audit log.
                    result = RuleResult(result.rule, False, f"non-boolean passed={result.passed!r}: {result.detail}")
            except Exception as exc:
                result = RuleResult(f"ERROR_{rule.code}", False, f"rule raised {exc!r}")
            results.append(result)
        return results

    def _evaluate(self, order: Order, policy: ClientPolicy, portfolio: Portfolio,
                  snapshot: MarketSnapshot) -> Decision:
        ctx = RuleContext(order, policy, portfolio, snapshot, self.universe, self.config)

        # Stage 1: integrity. Stop here on failure: later stages need a valid order.
        results = self._run(self.integrity_rules, ctx)
        if not all(r.passed for r in results):
            return Decision(order, Verdict.REJECTED, tuple(results))

        # Build the what-if state.
        instrument = self.universe[order.symbol]
        price = snapshot.quotes[order.symbol].price
        projection = project(order, portfolio, price, self.config.fee_bps)
        try:
            fresh_age = self.config.max_price_staleness_days
            before = exposures(projection.before, snapshot, self.universe, fresh_age)
            after = exposures(projection.after, snapshot, self.universe, fresh_age)
        except ValuationError as exc:
            results.append(RuleResult("VALUATION", False, str(exc)))
            return Decision(order, Verdict.REJECTED, tuple(results), projection)
        ctx = replace(ctx, instrument=instrument, projection=projection, before=before, after=after)

        # Stages 2 and 3: run everything so the audit log lists every reason.
        results += self._run(self.suitability_rules, ctx)
        results += self._run(self.limit_rules, ctx)

        stale = {s: {"as_of_day": p.as_of_day, "age": p.age} for s, p in sorted(before.stale.items())}
        if not results or not all(r.passed is True for r in results):
            return Decision(order, Verdict.REJECTED, tuple(results), projection, stale_valuations=stale)

        order_fp = order_fingerprint(order)
        state_fp = state_fingerprint(portfolio, policy, snapshot)
        token = ApprovalToken(order_fp, state_fp, self._sign(order_fp, state_fp))
        return Decision(order, Verdict.APPROVED, tuple(results), projection, token, stale_valuations=stale)
