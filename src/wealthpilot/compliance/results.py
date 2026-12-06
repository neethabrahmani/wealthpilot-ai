"""Value objects produced by the gate."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from wealthpilot.domain import Order, Verdict

if TYPE_CHECKING:
    from .projection import TradeProjection


@dataclass(frozen=True, slots=True)
class RuleResult:
    rule: str  # stable rule code, e.g. "SUIT_RISK"
    passed: bool
    detail: str


@dataclass(frozen=True, slots=True)
class ApprovalToken:
    """Proof that the gate approved *this* order against *this* portfolio state.

    ``signature`` is an HMAC computed with a secret that only the issuing gate
    holds, so the execution engine can check that the approval is genuine and
    that the portfolio has not changed since it was granted.
    """

    order_fingerprint: str
    state_fingerprint: str
    signature: str


@dataclass(frozen=True, slots=True)
class Decision:
    order: Order
    verdict: Verdict
    results: tuple[RuleResult, ...]
    projection: "TradeProjection | None" = None
    approval: ApprovalToken | None = None
    # Holdings valued from a stale / fallback price for this decision: {symbol: {as_of_day, age}}
    stale_valuations: dict | None = None

    @property
    def approved(self) -> bool:
        return self.verdict is Verdict.APPROVED and self.approval is not None

    @property
    def failures(self) -> tuple[RuleResult, ...]:
        return tuple(r for r in self.results if r.passed is not True)

    @property
    def reasons(self) -> tuple[str, ...]:
        return tuple(f"{r.rule}: {r.detail}" for r in self.failures)
