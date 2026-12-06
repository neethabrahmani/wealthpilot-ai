"""ExecutionAgent: submits a client's orders to the engine on that client's behalf only.

If a BUY is rejected only for size-type reasons (limits, cash, order size, stale-robustness),
it retries at most ``max_retries`` times at half the quantity. Nothing else is ever retried,
and a retry is a new order that passes through the full gate again.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import replace

from wealthpilot.domain import MarketSnapshot, Side
from wealthpilot.execution import ExecutionEngine, ExecutionReport
from wealthpilot.portfolio.rebalance import Plan

RETRYABLE = ("LIM_", "HARD_ORDER_SIZE", "HARD_NO_NEGATIVE_CASH")


class ExecutionAgent:
    def __init__(self, engine: ExecutionEngine, max_retries: int = 1):
        self.engine = engine
        self.max_retries = max_retries
        self.stats: Counter = Counter()
        self.rejections: Counter = Counter()

    def execute(self, client_id: str, plan: Plan, feed: MarketSnapshot) -> list[ExecutionReport]:
        reports = []
        for order in plan.orders:
            attempt = 0
            current = order
            while True:
                r = self.engine.submit(current, feed, acting_for=client_id)
                reports.append(r)
                if r.filled:
                    self.stats["filled"] += 1
                    self.stats[f"filled_{current.side.value}"] += 1
                    break
                self.stats["rejected"] += 1
                for reason in r.reasons:
                    self.rejections[reason.split(":")[0]] += 1
                codes = [x.split(":")[0] for x in r.reasons]
                retryable = current.side is Side.BUY and codes and all(c.startswith(RETRYABLE) for c in codes)
                if not retryable or attempt >= self.max_retries or current.quantity < 2:
                    break
                attempt += 1
                self.stats["retries"] += 1
                current = replace(current, order_id=f"{order.order_id}-r{attempt}", quantity=current.quantity // 2)
        return reports
