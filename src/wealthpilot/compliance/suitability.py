"""Suitability rules: is this *product* appropriate for this *client*?

Suitability looks at the instrument and the client's profile, not the
portfolio. It applies to **buy** orders only. Selling never increases a
client's exposure to an unsuitable product; in fact selling something that
has become unsuitable (for example after the client's risk profile was
lowered) is exactly what the system should do. Selling is still subject to
the integrity and compliance-limit rules.
"""

from __future__ import annotations

from wealthpilot.domain import Side

from .results import RuleResult
from .rules import Rule, RuleContext


class _BuyOnlyRule(Rule):
    def evaluate(self, ctx: RuleContext) -> RuleResult:
        if ctx.order.side is Side.SELL:
            return self.ok("sell reduces exposure; suitability not required")
        if ctx.instrument is None:  # explicit check, not `assert` (stripped by python -O)
            return self.fail("instrument not resolved")
        return self.check(ctx)

    def check(self, ctx: RuleContext) -> RuleResult:  # pragma: no cover - abstract
        raise NotImplementedError


class ProductRiskWithinProfile(_BuyOnlyRule):
    code = "SUIT_RISK"
    description = "Product risk rating <= min(client risk tolerance, objective risk ceiling)."

    def check(self, ctx: RuleContext) -> RuleResult:
        rating = ctx.instrument.risk_rating
        cap = ctx.policy.effective_max_product_risk
        if rating > cap:
            return self.fail(f"product risk {rating.name}({int(rating)}) exceeds client maximum {cap.name}({int(cap)})")
        return self.ok()


class SectorNotExcluded(_BuyOnlyRule):
    code = "SUIT_SECTOR_EXCLUDED"
    description = "Sector is not on the client's exclusion list (e.g. ESG screens)."

    def check(self, ctx: RuleContext) -> RuleResult:
        if ctx.instrument.sector in ctx.policy.excluded_sectors:
            return self.fail(f"sector {ctx.instrument.sector!r} is excluded by client")
        return self.ok()


class SymbolNotExcluded(_BuyOnlyRule):
    code = "SUIT_SYMBOL_EXCLUDED"
    description = "Instrument is not on the client's restricted list."

    def check(self, ctx: RuleContext) -> RuleResult:
        if ctx.instrument.symbol in ctx.policy.excluded_symbols:
            return self.fail(f"symbol {ctx.instrument.symbol!r} is restricted for client")
        return self.ok()


class ComplexProductPermission(_BuyOnlyRule):
    code = "SUIT_COMPLEX"
    description = "Complex / leveraged products require explicit client permission."

    def check(self, ctx: RuleContext) -> RuleResult:
        if ctx.instrument.complex_product and not ctx.policy.allow_complex_products:
            return self.fail("complex product not permitted for client")
        return self.ok()


class HorizonCompatible(_BuyOnlyRule):
    code = "SUIT_HORIZON"
    description = "Product's minimum holding horizon fits the client's horizon."

    def check(self, ctx: RuleContext) -> RuleResult:
        need, have = ctx.instrument.min_horizon_years, ctx.policy.horizon_years
        if need > have:
            return self.fail(f"product needs {need}y horizon, client has {have}y")
        return self.ok()


class LiquidityCompatible(_BuyOnlyRule):
    code = "SUIT_LIQUIDITY"
    description = "Product can be liquidated within the client's liquidity requirement."

    def check(self, ctx: RuleContext) -> RuleResult:
        need, limit = ctx.instrument.liquidity_days, ctx.policy.max_liquidity_days
        if need > limit:
            return self.fail(f"product needs {need} days to liquidate, client allows {limit}")
        return self.ok()


class AssetClassPermitted(_BuyOnlyRule):
    code = "SUIT_ASSET_CLASS"
    description = "Asset class is permitted (has a non-zero limit) in the client's policy."

    def check(self, ctx: RuleContext) -> RuleResult:
        cap = ctx.policy.asset_class_limits.get(ctx.instrument.asset_class)
        if cap is None or cap <= 0:
            return self.fail(f"asset class {ctx.instrument.asset_class.value!r} not permitted")
        return self.ok()


SUITABILITY_RULES: tuple[Rule, ...] = (
    ProductRiskWithinProfile(), SectorNotExcluded(), SymbolNotExcluded(), ComplexProductPermission(),
    HorizonCompatible(), LiquidityCompatible(), AssetClassPermitted(),
)
