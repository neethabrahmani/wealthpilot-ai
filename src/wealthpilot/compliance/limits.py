"""Portfolio-level compliance limits, checked on the projected post-trade state.

Two kinds of limit:

* **Hard limits** must hold after every trade, no exceptions: no short
  positions, no negative cash (no leverage), and the per-order size cap.

* **Band limits** (position cap, sector cap, asset-class cap, minimum cash)
  use the *non-worsening* rule. A trade passes if, after it, the limit is
  respected, **or** the excess over the limit is no larger than it already
  was. Prices move every day, so a portfolio can drift over a cap without
  any trade (a *passive* breach). Selling to reduce that breach must be
  allowed, or the system could never repair it. Creating a breach, or
  making an existing one worse, is never allowed.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Mapping

from wealthpilot.domain.money import ZERO

from wealthpilot.domain import Side

from .projection import Exposures, worst_case_weights
from .results import RuleResult
from .rules import Rule, RuleContext


def _excess(value: Decimal, cap: Decimal) -> Decimal:
    return max(ZERO, value - cap)


class _BandRule(Rule):
    """Applies the non-worsening rule to a set of named exposures."""

    def measure(self, exp: Exposures, ctx: RuleContext) -> Mapping[str, tuple[Decimal, Decimal]]:
        """Return {label: (value, cap)}. Value above cap is a breach."""
        raise NotImplementedError  # pragma: no cover

    def evaluate(self, ctx: RuleContext) -> RuleResult:
        if ctx.before is None or ctx.after is None:
            return self.fail("exposures not computed")
        before = self.measure(ctx.before, ctx)
        after = self.measure(ctx.after, ctx)
        problems = []
        for label, (value, cap) in after.items():
            excess_after = _excess(value, cap)
            if excess_after == ZERO:
                continue
            b_value, b_cap = before.get(label, (ZERO, cap))
            excess_before = _excess(b_value, b_cap)
            if excess_after > excess_before:
                verb = "creates" if excess_before == ZERO else "worsens"
                problems.append(f"{verb} breach of {label}: {value:.4%} > cap {cap:.2%}")
        return self.fail("; ".join(problems)) if problems else self.ok()


class PositionConcentration(_BandRule):
    code = "LIM_POSITION"
    description = "Each single position <= max_position_weight of NAV."

    def measure(self, exp, ctx):
        cap = ctx.policy.max_position_weight
        return {f"position {s}": (w, cap) for s, w in exp.position_weights.items()}


class SectorConcentration(_BandRule):
    code = "LIM_SECTOR"
    description = "Each sector <= max_sector_weight of NAV."

    def measure(self, exp, ctx):
        cap = ctx.policy.max_sector_weight
        return {f"sector {s}": (w, cap) for s, w in exp.sector_weights.items()}


class AssetClassAllocation(_BandRule):
    code = "LIM_ASSET_CLASS"
    description = "Each asset class <= its policy limit (absent class => limit 0)."

    def measure(self, exp, ctx):
        limits = ctx.policy.asset_class_limits
        return {f"asset class {ac.value}": (w, limits.get(ac, ZERO)) for ac, w in exp.asset_class_weights.items()}


class MinimumCash(Rule):
    code = "LIM_MIN_CASH"
    description = "Cash >= min_cash_weight of NAV (non-worsening)."

    def evaluate(self, ctx: RuleContext) -> RuleResult:
        if ctx.before is None or ctx.after is None:
            return self.fail("exposures not computed")
        floor = ctx.policy.min_cash_weight
        short_after = max(ZERO, floor - ctx.after.cash_weight)
        short_before = max(ZERO, floor - ctx.before.cash_weight)
        if short_after > ZERO and short_after > short_before:
            return self.fail(f"cash {ctx.after.cash_weight:.4%} below floor {floor:.2%}")
        return self.ok()


class NoNegativeCash(Rule):
    code = "HARD_NO_NEGATIVE_CASH"
    description = "Cash never goes below zero (no leverage / overdraft)."

    def evaluate(self, ctx: RuleContext) -> RuleResult:
        if ctx.projection is None:
            return self.fail("projection missing")
        cash = ctx.projection.after.cash
        return self.fail(f"cash would be {cash}") if cash < ZERO else self.ok()


class NoShortPosition(Rule):
    code = "HARD_NO_SHORT"
    description = "No position quantity ever goes below zero."

    def evaluate(self, ctx: RuleContext) -> RuleResult:
        if ctx.projection is None:
            return self.fail("projection missing")
        shorts = {s: q for s, q in ctx.projection.after.positions.items() if q < 0}
        return self.fail(f"would create short position(s) {shorts}") if shorts else self.ok()


class OrderSizeCap(Rule):
    code = "HARD_ORDER_SIZE"
    description = "Single order notional <= max_order_weight of pre-trade NAV (fat-finger guard)."

    def evaluate(self, ctx: RuleContext) -> RuleResult:
        if ctx.projection is None or ctx.before is None:
            return self.fail("projection missing")
        weight = ctx.projection.notional / ctx.before.nav
        cap = ctx.policy.max_order_weight
        return self.fail(f"order is {weight:.4%} of NAV > cap {cap:.2%}") if weight > cap else self.ok()


class StaleValuationGuard(Rule):
    """Decision 1 safeguards: stale valuations must never hide a breach or enable risk-taking blindly.

    Applies to BUY orders when any holding is valued from a stale or fallback price:
      * if any stale price is older than ``max_stale_valuation_days``, reject (valuation unreliable);
      * otherwise re-check every band limit in the WORST case of each stale price's uncertainty
        band (price x [1-h, 1+h], h = per_sqrt_day x sqrt(age), capped). The non-worsening rule is
        applied to the worst-case excess, so a buy passes only if it is safe whatever the true
        prices turn out to be within the band.
    Sells are not blocked by THIS rule. That is only safe together with the fail-closed rule below:
    a sell is NOT automatically safe, because its fee raises every other weight (AI audit log 18).
    """

    code = "LIM_STALE_ROBUST"
    description = "Risk-increasing trades must be compliant under worst-case stale valuations."

    def evaluate(self, ctx: RuleContext) -> RuleResult:
        if ctx.before is None or ctx.after is None:
            return self.fail("exposures not computed")
        stale = {**ctx.before.stale, **ctx.after.stale}
        if ctx.order.side is Side.SELL or not stale:
            return self.ok("no stale valuation" if not stale else "sell: risk-reducing")
        cfg = ctx.config
        too_old = {s: p.age for s, p in stale.items() if p.age > cfg.max_stale_valuation_days}
        if too_old:
            return self.fail(f"valuation too stale for a risk-increasing trade: {too_old}")
        args = (ctx.universe, cfg.stale_haircut_per_sqrt_day, cfg.max_stale_haircut)
        w_before, cash_before = worst_case_weights(ctx.before, *args)
        w_after, cash_after = worst_case_weights(ctx.after, *args)
        policy = ctx.policy
        problems = []
        for label, w in w_after.items():
            if label.startswith("position "):
                cap = policy.max_position_weight
            elif label.startswith("sector "):
                cap = policy.max_sector_weight
            else:
                cap = next((v for k, v in policy.asset_class_limits.items() if k.value == label[len("asset class "):]), ZERO)
            excess_after = _excess(w, cap)
            if excess_after > ZERO and excess_after > _excess(w_before.get(label, ZERO), cap):
                problems.append(f"worst-case {label} {w:.4%} > cap {cap:.2%}")
        floor = policy.min_cash_weight
        short_after, short_before = max(ZERO, floor - cash_after), max(ZERO, floor - cash_before)
        if short_after > ZERO and short_after > short_before:
            problems.append(f"worst-case cash {cash_after:.4%} < floor {floor:.2%}")
        ages = {s: p.age for s, p in stale.items()}
        return self.fail("; ".join(problems) + f" (stale ages {ages})") if problems else self.ok(f"robust under stale ages {ages}")


class UnverifiableValuationGuard(Rule):
    """Fail closed when compliance cannot be verified at true prices.

    If any holding of the client (before or after the trade) has no fresh quote today, its true
    price is unknown and unbounded, so its true weight may already exceed its cap. Every trade,
    including a sell, pays a fee that lowers NAV and so raises that weight: it could worsen a breach
    nobody can see. Under ``stale_holdings_policy = "fail_closed"`` no trade is allowed until every
    holding is freshly priced. When every holding is freshly priced, the valuation equals the market
    price, so the other limit rules are then exact.

    This is the minimal rule that gives that guarantee without assuming a bound on price jumps:
    with an unbounded price, any holding's weight can approach 100%, above any cap below 100%.
    """

    code = "LIM_STALE_UNVERIFIABLE"
    description = "No trade while any holding lacks a fresh price (fail-closed)."

    def evaluate(self, ctx: RuleContext) -> RuleResult:
        if ctx.config.stale_holdings_policy != "fail_closed":
            return self.ok("policy worst_case_band: handled by LIM_STALE_ROBUST")
        if ctx.before is None or ctx.after is None:
            return self.fail("exposures not computed")
        stale = {**ctx.before.stale, **ctx.after.stale}
        if not stale:
            return self.ok("every holding freshly priced")
        ages = {s: p.age for s, p in sorted(stale.items())}
        return self.fail(f"holdings without a fresh price (age in days) {ages}: compliance at true prices "
                         f"cannot be verified, so no trade (buy or sell) is allowed")


LIMIT_RULES: tuple[Rule, ...] = (
    NoShortPosition(), NoNegativeCash(), OrderSizeCap(),
    PositionConcentration(), SectorConcentration(), AssetClassAllocation(), MinimumCash(), StaleValuationGuard(),
    UnverifiableValuationGuard(),
)
