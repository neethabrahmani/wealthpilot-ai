"""Input schemas for user-supplied datasets (dashboard uploads).

The columns mirror the existing domain models exactly (``ClientPolicy``, ``Portfolio``,
``Instrument``, published price quotes), so an upload can only express what the engine can
represent. Nothing here relaxes a model rule: every row is finally built through the model's own
validating constructor.
"""

from __future__ import annotations

from dataclasses import dataclass

from wealthpilot.domain import AssetClass, Objective

CASH_SYMBOL = "CASH"  # reserved holdings row carrying the client's cash balance
LIST_SEPARATOR = ";"  # inside a CSV cell, e.g. excluded_sectors = "tobacco;energy"
MAX_UPLOAD_BYTES = 25 * 1024 * 1024
MAX_ROWS = 500_000
MIN_TRADING_DAYS = 2
SHORT_HISTORY_DAYS = 63  # below this, the risk model leans on its configured priors

LIMIT_COLUMNS = {f"limit_{ac.value}": ac for ac in AssetClass}
OBJECTIVES = tuple(o.value for o in Objective)
ASSET_CLASSES = tuple(ac.value for ac in AssetClass)


@dataclass(frozen=True)
class Column:
    name: str
    required: bool
    description: str
    used_by_engine: bool = True


CLIENT_COLUMNS: tuple[Column, ...] = (
    Column("client_id", True, "Unique id: letters, digits, '-' or '_' (max 32)"),
    Column("objective", True, "One of: " + ", ".join(OBJECTIVES)),
    Column("risk_tolerance", True, "Integer 1 (conservative) to 5 (aggressive)"),
    Column("horizon_years", True, "Investment horizon in whole years (>= 0)"),
    Column("max_liquidity_days", True, "Liquidity requirement: max business days to liquidate a product"),
    Column("max_position_weight", True, "Max weight of one instrument, fraction of NAV (0-1)"),
    Column("max_sector_weight", True, "Max weight of one sector, fraction of NAV (0-1)"),
    Column("min_cash_weight", True, "Minimum cash, fraction of NAV (0-1)"),
    Column("max_order_weight", False, "Max size of one order, fraction of NAV (0-1, > 0). Default 0.20"),
    *(Column(c, False, f"Max {ac.value} allocation (0-1). Blank or absent = asset class NOT permitted")
      for c, ac in LIMIT_COLUMNS.items()),
    Column("allow_complex_products", False, "true/false. Default false"),
    Column("excluded_sectors", False, f"Sectors the client must never buy, separated by '{LIST_SEPARATOR}'"),
    Column("excluded_symbols", False, f"Symbols the client must never buy, separated by '{LIST_SEPARATOR}'"),
    Column("trading_suspended", False, "true/false. Default false (true = no orders at all)"),
    Column("segment", False, "Free label used only to group results (e.g. 'retail')", used_by_engine=False),
)

HOLDING_COLUMNS: tuple[Column, ...] = (
    Column("client_id", True, "Must match a client in the client profiles"),
    Column("symbol", True, f"Instrument symbol, or {CASH_SYMBOL} for the cash balance (exactly one per client)"),
    Column("quantity", True, f"Whole units (> 0). For the {CASH_SYMBOL} row: the cash amount (>= 0, max 2 decimals)"),
    Column("avg_purchase_price", False, "Accepted for reference only: the engine has no cost basis",
           used_by_engine=False),
)

MARKET_COLUMNS: tuple[Column, ...] = (
    Column("date", True, "Trading date, YYYY-MM-DD. Every distinct date is one trading day"),
    Column("symbol", True, "Instrument symbol (must be in the instrument list)"),
    Column("price", True, "Market price (> 0). A missing (date, symbol) row = no quote that day"),
    Column("liquidity_days", False, "Days to liquidate on that date (>= 0). Default: the instrument's value"),
    Column("volume", False, "Accepted for reference only: the engine does not model volume",
           used_by_engine=False),
)

INSTRUMENT_COLUMNS: tuple[Column, ...] = (
    Column("symbol", True, "Upper-case symbol, e.g. GOVS"),
    Column("asset_class", True, "One of: " + ", ".join(ASSET_CLASSES)),
    Column("sector", True, "Sector name (used by sector caps and exclusions)"),
    Column("risk_rating", True, "Integer 1-5, compared with the client's risk tolerance"),
    Column("liquidity_days", True, "Normal business days to liquidate (>= 0)"),
    Column("complex_product", False, "true/false. Default false"),
    Column("min_horizon_years", False, "Shortest suitable horizon in years. Default 0"),
)

SCHEMAS: dict[str, tuple[Column, ...]] = {
    "clients": CLIENT_COLUMNS,
    "holdings": HOLDING_COLUMNS,
    "market": MARKET_COLUMNS,
    "instruments": INSTRUMENT_COLUMNS,
}
