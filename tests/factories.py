"""Deterministic synthetic test data shared by unit, property and adversarial tests."""

from __future__ import annotations

from decimal import Decimal

from wealthpilot.domain import (
    AssetClass, ClientPolicy, Instrument, MarketSnapshot, Objective, Order, Portfolio, RiskLevel, Side,
)

D = Decimal

UNIVERSE: dict[str, Instrument] = {
    i.symbol: i
    for i in [
        Instrument("GOVB", AssetClass.BOND, "government", RiskLevel.CONSERVATIVE, 1, False, 0),
        Instrument("CORPB", AssetClass.BOND, "financials", RiskLevel.MODERATELY_CONSERVATIVE, 2, False, 1),
        Instrument("TBILL", AssetClass.CASH_EQUIVALENT, "government", RiskLevel.CONSERVATIVE, 1, False, 0),
        Instrument("BLUE", AssetClass.EQUITY, "technology", RiskLevel.MODERATE, 1, False, 3),
        Instrument("BANK", AssetClass.EQUITY, "financials", RiskLevel.MODERATE, 1, False, 3),
        Instrument("SMALL", AssetClass.EQUITY, "technology", RiskLevel.MODERATELY_AGGRESSIVE, 3, False, 5),
        Instrument("OIL", AssetClass.EQUITY, "energy", RiskLevel.MODERATELY_AGGRESSIVE, 1, False, 3),
        Instrument("TOBAC", AssetClass.EQUITY, "tobacco", RiskLevel.MODERATE, 1, False, 3),
        Instrument("GOLD", AssetClass.COMMODITY, "commodities", RiskLevel.MODERATE, 1, False, 2),
        Instrument("REIT", AssetClass.REAL_ESTATE, "real_estate", RiskLevel.MODERATE, 5, False, 5),
        Instrument("LEV3X", AssetClass.EQUITY, "technology", RiskLevel.AGGRESSIVE, 1, True, 1),
        Instrument("PVTEQ", AssetClass.ALTERNATIVE, "private_equity", RiskLevel.AGGRESSIVE, 90, True, 7),
    ]
}

PRICES: dict[str, Decimal] = {
    "GOVB": D("100.00"), "CORPB": D("98.50"), "TBILL": D("50.00"), "BLUE": D("150.00"),
    "BANK": D("40.00"), "SMALL": D("25.00"), "OIL": D("80.00"), "TOBAC": D("30.00"),
    "GOLD": D("190.00"), "REIT": D("60.00"), "LEV3X": D("12.00"), "PVTEQ": D("1000.00"),
}


def snapshot(day: int = 0, prices: dict[str, Decimal] | None = None) -> MarketSnapshot:
    return MarketSnapshot.from_prices(day, prices or PRICES)


def moderate_policy(client_id: str = "C001", **overrides) -> ClientPolicy:
    kwargs = dict(
        client_id=client_id,
        risk_tolerance=RiskLevel.MODERATE,
        objective=Objective.BALANCED,
        horizon_years=5,
        asset_class_limits={
            AssetClass.EQUITY: D("0.60"), AssetClass.BOND: D("0.70"), AssetClass.CASH_EQUIVALENT: D("0.30"),
            AssetClass.COMMODITY: D("0.10"), AssetClass.REAL_ESTATE: D("0.10"),
        },
        max_position_weight=D("0.10"),
        max_sector_weight=D("0.30"),
        min_cash_weight=D("0.02"),
        max_order_weight=D("0.20"),
        max_liquidity_days=5,
        excluded_sectors=frozenset({"tobacco"}),
    )
    kwargs.update(overrides)
    return ClientPolicy(**kwargs)


def conservative_policy(client_id: str = "C002", **overrides) -> ClientPolicy:
    kwargs = dict(
        client_id=client_id,
        risk_tolerance=RiskLevel.CONSERVATIVE,
        objective=Objective.CAPITAL_PRESERVATION,
        horizon_years=1,
        asset_class_limits={AssetClass.BOND: D("0.90"), AssetClass.CASH_EQUIVALENT: D("0.50")},
        max_position_weight=D("0.40"),
        max_sector_weight=D("0.80"),
        min_cash_weight=D("0.05"),
        max_liquidity_days=1,
    )
    kwargs.update(overrides)
    return ClientPolicy(**kwargs)


def cash_portfolio(client_id: str = "C001", cash: str = "100000.00", **positions: int) -> Portfolio:
    return Portfolio(client_id, D(cash), positions)


def order(symbol: str = "BLUE", qty: int = 10, side: Side = Side.BUY, client_id: str = "C001",
          order_id: str = "O-1") -> Order:
    return Order(order_id, client_id, symbol, side, qty)
