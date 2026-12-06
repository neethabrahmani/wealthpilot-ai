"""Validate parsed uploads against each other and build the engine's own input types.

Output of a successful validation is exactly what the synthetic generator produces: a
``MarketPath`` and a list of ``ClientAccount``. The orchestrator, agents, pre-trade gate, execution
engine, post-trade checker and audit trail are then used unchanged, so an upload cannot reach a
portfolio by any other route than the existing safety controls.

Every problem is reported (never silently dropped):
  error   - the run is blocked until it is fixed
  warning - the run is allowed; the consequence is explained (e.g. a holding the client may not
            hold will be sold by the agents through the gate)
  notice  - information (e.g. a column that is accepted but not used by the engine)
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Mapping

from wealthpilot.clients import ClientAccount
from wealthpilot.clients.generator import investable_capacity, suitable_instruments
from wealthpilot.compliance import measure_breaches
from wealthpilot.domain import AssetClass, ClientPolicy, Instrument, MarketSnapshot, Objective, Portfolio, RiskLevel
from wealthpilot.market import MarketPath

from .market import UploadedMarketPath, build_market_path
from .parsing import Issue, ParsedTable, Row
from .schema import CASH_SYMBOL, LIMIT_COLUMNS, LIST_SEPARATOR, MIN_TRADING_DAYS, SHORT_HISTORY_DAYS

_CLIENT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
_TRUE, _FALSE = {"true", "yes", "y", "1"}, {"false", "no", "n", "0", ""}


@dataclass
class ValidationResult:
    mode: str  # "uploaded" (all files) or "clients_with_synthetic_market"
    issues: list[Issue] = field(default_factory=list)
    accounts: list[ClientAccount] = field(default_factory=list)
    path: MarketPath | None = None
    universe: dict[str, Instrument] = field(default_factory=dict)
    counts: dict[str, int] = field(default_factory=dict)
    reference_fields: dict[str, dict] = field(default_factory=dict)  # accepted, unused: avg prices, volumes
    pre_run_breaches: dict[str, list[str]] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not self.errors and self.path is not None and bool(self.accounts)

    @property
    def errors(self) -> list[Issue]:
        return [i for i in self.issues if i.severity == "error"]

    @property
    def warnings(self) -> list[Issue]:
        return [i for i in self.issues if i.severity == "warning"]

    @property
    def notices(self) -> list[Issue]:
        return [i for i in self.issues if i.severity == "notice"]


class _Collector:
    def __init__(self, issues: list[Issue], file: str):
        self.issues, self.file = issues, file

    def error(self, msg: str, row: Row | int | None = None, column: str | None = None) -> None:
        self.issues.append(Issue("error", self.file, msg, _num(row), column))

    def warning(self, msg: str, row: Row | int | None = None, column: str | None = None) -> None:
        self.issues.append(Issue("warning", self.file, msg, _num(row), column))

    def notice(self, msg: str, row: Row | int | None = None, column: str | None = None) -> None:
        self.issues.append(Issue("notice", self.file, msg, _num(row), column))


def _num(row) -> int | None:
    return row.number if isinstance(row, Row) else row


# ---------------------------------------------------------------- field readers
# Each returns the parsed value, or None after recording an error for that row/column.

def _req(c: _Collector, r: Row, col: str) -> str | None:
    v = r.values.get(col, "")
    if v == "":
        c.error(f"missing value for '{col}'", r, col)
        return None
    return v


def _int(c: _Collector, r: Row, col: str, lo: int | None = None, hi: int | None = None,
         default: int | None = None) -> int | None:
    v = r.values.get(col, "")
    if v == "" and default is not None:
        return default
    if v == "":
        c.error(f"missing value for '{col}'", r, col)
        return None
    try:
        d = Decimal(v)
        if not d.is_finite() or d != d.to_integral_value():
            raise InvalidOperation
        n = int(d)
    except (InvalidOperation, ValueError):
        c.error(f"'{col}' must be a whole number, got {v!r}", r, col)
        return None
    if (lo is not None and n < lo) or (hi is not None and n > hi):
        rng = f"{lo}..{hi}" if hi is not None else f">= {lo}"
        c.error(f"'{col}' must be {rng}, got {n}", r, col)
        return None
    return n


def _dec(c: _Collector, r: Row, col: str, *, positive: bool = False, weight: bool = False,
         required: bool = True) -> Decimal | None:
    v = r.values.get(col, "")
    if v == "":
        if required:
            c.error(f"missing value for '{col}'", r, col)
        return None
    try:
        d = Decimal(v)
        if not d.is_finite():
            raise InvalidOperation
    except InvalidOperation:
        c.error(f"'{col}' must be a number, got {v!r}", r, col)
        return None
    if weight and not Decimal(0) <= d <= Decimal(1):
        c.error(f"'{col}' must be a fraction between 0 and 1 (e.g. 0.10 for 10%), got {v}", r, col)
        return None
    if positive and d <= 0:
        c.error(f"'{col}' must be greater than 0, got {v}", r, col)
        return None
    return d


def _bool(c: _Collector, r: Row, col: str) -> bool | None:
    v = r.values.get(col, "").lower()
    if v in _TRUE:
        return True
    if v in _FALSE:
        return False
    c.error(f"'{col}' must be true or false, got {r.values.get(col)!r}", r, col)
    return None


def _list(r: Row, col: str) -> list[str]:
    return [x.strip() for x in r.values.get(col, "").split(LIST_SEPARATOR) if x.strip()]


# ------------------------------------------------------------------ instruments

def validate_instruments(table: ParsedTable, issues: list[Issue]) -> dict[str, Instrument]:
    c = _Collector(issues, "instruments")
    out: dict[str, Instrument] = {}
    for r in table.rows:
        sym = _req(c, r, "symbol")
        ac = _req(c, r, "asset_class")
        sector = _req(c, r, "sector")
        risk = _int(c, r, "risk_rating", 1, 5)
        liq = _int(c, r, "liquidity_days", 0)
        horizon = _int(c, r, "min_horizon_years", 0, default=0)
        cx = _bool(c, r, "complex_product")
        if None in (sym, ac, sector, risk, liq, horizon, cx):
            continue
        if sym in out:
            c.error(f"duplicate symbol {sym}", r, "symbol")
            continue
        if sym == CASH_SYMBOL:
            c.error(f"{CASH_SYMBOL} is reserved for cash balances", r, "symbol")
            continue
        try:
            out[sym] = Instrument(sym, AssetClass(ac.lower()), sector, RiskLevel(risk), liq, cx, horizon)
        except ValueError as exc:
            c.error(str(exc), r)
    return out


# ----------------------------------------------------------------------- market

def validate_market(table: ParsedTable, universe: Mapping[str, Instrument], issues: list[Issue]):
    """-> (dates, prices[day][symbol], liquidity[day][symbol], volumes) or None on errors."""
    c = _Collector(issues, "market")
    start_errors = len([i for i in issues if i.severity == "error"])
    rows: dict[tuple[date, str], tuple[Decimal, int | None, str]] = {}
    unknown: dict[str, int] = {}
    for r in table.rows:
        d_txt, sym = _req(c, r, "date"), _req(c, r, "symbol")
        price = _dec(c, r, "price", positive=True)
        liq = _int(c, r, "liquidity_days", 0) if r.values.get("liquidity_days", "") != "" else None
        if r.values.get("volume", "") != "":
            _dec(c, r, "volume")  # validated even though unused, so bad data is still reported
        if d_txt is None or sym is None or price is None:
            continue
        try:
            d = date.fromisoformat(d_txt)
        except ValueError:
            c.error(f"'date' must be YYYY-MM-DD, got {d_txt!r}", r, "date")
            continue
        if sym not in universe:
            unknown.setdefault(sym, r.number)
            continue
        if (d, sym) in rows:
            c.error(f"duplicate price for {sym} on {d}", r)
            continue
        rows[(d, sym)] = (price, liq, r.values.get("volume", ""))
    for sym, line in unknown.items():
        c.error(f"unknown symbol {sym!r} (not in the instrument list)", line, "symbol")
    if len([i for i in issues if i.severity == "error"]) > start_errors:
        return None
    dates = sorted({d for d, _ in rows})
    if len(dates) < MIN_TRADING_DAYS:
        c.error(f"at least {MIN_TRADING_DAYS} trading dates are needed, found {len(dates)}")
        return None
    symbols = sorted({s for _, s in rows})
    first = [s for s in symbols if (dates[0], s) not in rows]
    if first:
        c.error(f"every symbol needs a price on the first date ({dates[0]}) so holdings can be valued; "
                f"missing: {', '.join(first)}")
        return None
    idx = {d: i for i, d in enumerate(dates)}
    prices: list[dict[str, Decimal]] = [{} for _ in dates]
    liquidity: list[dict[str, int]] = [{} for _ in dates]
    volumes: dict[str, dict[str, str]] = {}
    for (d, s), (p, liq, vol) in rows.items():
        prices[idx[d]][s] = p
        if liq is not None:
            liquidity[idx[d]][s] = liq
        if vol:
            volumes.setdefault(str(d), {})[s] = vol
    gaps = len(dates) * len(symbols) - len(rows)
    if gaps:
        c.warning(f"{gaps} (date, symbol) prices are missing. On such a day that symbol cannot be traded, and "
                  "a client holding it is frozen (no orders) until a fresh price arrives: the existing "
                  "fail-closed rule.")
    if len(dates) < SHORT_HISTORY_DAYS:
        c.warning(f"only {len(dates)} trading dates: risk estimates rely mostly on the configured priors")
    not_traded = sorted(set(universe) - set(symbols))
    if not_traded:
        c.notice(f"{len(not_traded)} instrument(s) have no market data and are not tradable in this run: "
                 + ", ".join(not_traded))
    return dates, prices, liquidity, volumes


# ---------------------------------------------------------------------- clients

def validate_clients(table: ParsedTable, known_symbols: set[str], known_sectors: set[str],
                     issues: list[Issue]) -> tuple[dict[str, ClientPolicy], dict[str, str]]:
    c = _Collector(issues, "clients")
    policies: dict[str, ClientPolicy] = {}
    segments: dict[str, str] = {}
    if not any(col in table.columns for col in LIMIT_COLUMNS):
        c.error("no asset-class limit columns (limit_equity, limit_bond, ...): every asset class would be "
                "forbidden. Add at least one limit column.")
    for r in table.rows:
        cid = _req(c, r, "client_id")
        if cid is not None and not _CLIENT_ID_RE.match(cid):
            c.error(f"client_id {cid!r} may contain only letters, digits, '-' and '_' (max 32)", r, "client_id")
            cid = None
        if cid is not None and cid in policies:
            c.error(f"duplicate client_id {cid}", r, "client_id")
            continue
        obj_txt = _req(c, r, "objective")
        objective = None
        if obj_txt is not None:
            try:
                objective = Objective(obj_txt.lower())
            except ValueError:
                c.error(f"unknown objective {obj_txt!r}; use one of "
                        + ", ".join(o.value for o in Objective), r, "objective")
        risk = _int(c, r, "risk_tolerance", 1, 5)
        horizon = _int(c, r, "horizon_years", 0)
        liq = _int(c, r, "max_liquidity_days", 0)
        pos = _dec(c, r, "max_position_weight", weight=True)
        sec = _dec(c, r, "max_sector_weight", weight=True)
        cash = _dec(c, r, "min_cash_weight", weight=True)
        order = _dec(c, r, "max_order_weight", weight=True, required=False)
        if order is not None and order == 0:
            c.error("'max_order_weight' must be greater than 0", r, "max_order_weight")
            order = None
            bad_order = True
        else:
            bad_order = False
        limits: dict[AssetClass, Decimal] = {}
        bad_limit = False
        for col, ac in LIMIT_COLUMNS.items():
            if r.values.get(col, "") != "":
                v = _dec(c, r, col, weight=True)
                if v is None:
                    bad_limit = True
                elif v > 0:
                    limits[ac] = v
        complex_ok = _bool(c, r, "allow_complex_products")
        suspended = _bool(c, r, "trading_suspended")
        ex_symbols = _list(r, "excluded_symbols")
        for s in ex_symbols:
            if s not in known_symbols:
                c.error(f"excluded symbol {s!r} is not a known instrument", r, "excluded_symbols")
                bad_limit = True
        ex_sectors = _list(r, "excluded_sectors")
        for s in ex_sectors:
            if s not in known_sectors:
                c.warning(f"excluded sector {s!r} matches no instrument (no effect)", r, "excluded_sectors")
        if None in (cid, objective, risk, horizon, liq, pos, sec, cash, complex_ok, suspended) or bad_limit or bad_order:
            continue
        kwargs = dict(max_order_weight=order) if order is not None else {}
        try:
            policies[cid] = ClientPolicy(
                client_id=cid, risk_tolerance=RiskLevel(risk), objective=objective, horizon_years=horizon,
                asset_class_limits=limits, max_position_weight=pos, max_sector_weight=sec, min_cash_weight=cash,
                max_liquidity_days=liq, allow_complex_products=complex_ok, excluded_sectors=frozenset(ex_sectors),
                excluded_symbols=frozenset(ex_symbols), trading_suspended=suspended, **kwargs)
        except (ValueError, TypeError) as exc:
            c.error(str(exc), r)
            continue
        segments[cid] = r.values.get("segment", "") or "uploaded"
        if not limits:
            c.warning(f"{cid}: no asset class is permitted, so the client can only hold cash", r)
    return policies, segments


# --------------------------------------------------------------------- holdings

def validate_holdings(table: ParsedTable, policies: Mapping[str, ClientPolicy], tradable: Mapping[str, Instrument],
                      known_symbols: set[str], issues: list[Issue]):
    """-> (portfolios, avg_prices) ; avg_prices are reference-only."""
    c = _Collector(issues, "holdings")
    cash: dict[str, Decimal] = {}
    positions: dict[str, dict[str, int]] = {}
    avg_prices: dict[str, dict[str, str]] = {}
    for r in table.rows:
        cid, sym = _req(c, r, "client_id"), _req(c, r, "symbol")
        if cid is None or sym is None:
            continue
        if cid not in policies:
            c.error(f"client {cid!r} is not in the client profiles", r, "client_id")
            continue
        if r.values.get("avg_purchase_price", "") != "":
            if _dec(c, r, "avg_purchase_price", positive=True) is not None and sym != CASH_SYMBOL:
                avg_prices.setdefault(cid, {})[sym] = r.values["avg_purchase_price"]
        if sym == CASH_SYMBOL:
            amount = _dec(c, r, "quantity")
            if amount is None:
                continue
            if amount < 0:
                c.error(f"{cid}: cash cannot be negative (no leverage), got {amount}", r, "quantity")
            elif amount != amount.quantize(Decimal("0.01")):
                c.error(f"{cid}: cash must have at most 2 decimal places, got {amount}", r, "quantity")
            elif cid in cash:
                c.error(f"{cid}: more than one {CASH_SYMBOL} row", r, "symbol")
            else:
                cash[cid] = amount
            continue
        if sym not in known_symbols:
            c.error(f"unknown symbol {sym!r}", r, "symbol")
            continue
        if sym not in tradable:
            c.error(f"{cid}: holding {sym} has no market data in this run, so it could never be valued", r, "symbol")
            continue
        qty = _int(c, r, "quantity", 1)
        if qty is None:
            continue
        if sym in positions.get(cid, {}):
            c.error(f"{cid}: duplicate holding row for {sym}", r, "symbol")
            continue
        positions.setdefault(cid, {})[sym] = qty
    portfolios: dict[str, Portfolio] = {}
    for cid in policies:
        if cid not in cash:
            c.error(f"{cid}: no {CASH_SYMBOL} row (every client needs exactly one, use 0 for no cash)")
            continue
        portfolios[cid] = Portfolio(cid, cash[cid], positions.get(cid, {}))
    return portfolios, avg_prices


# ---------------------------------------------------------------------- dataset

def validate_dataset(clients: ParsedTable, holdings: ParsedTable, *, market: ParsedTable | None = None,
                     instruments: ParsedTable | None = None, default_universe: Mapping[str, Instrument],
                     synthetic_path: MarketPath | None = None) -> ValidationResult:
    """Cross-validate the files and, if there are no errors, build the engine's inputs.

    ``market=None`` selects the "my clients + synthetic market" mode: ``synthetic_path`` (built by
    the existing simulator from the scenario seed) supplies prices and the instrument universe.
    """
    if market is None and synthetic_path is None:
        raise ValueError("either an uploaded market table or a synthetic market path is required")
    res = ValidationResult("uploaded" if market is not None else "clients_with_synthetic_market")
    tables = [t for t in (clients, holdings, market, instruments) if t is not None]
    for t in tables:
        res.issues.extend(t.issues)
    if not all(t.ok for t in tables):
        return res

    if instruments is not None:
        if market is None:
            res.issues.append(Issue("error", "instruments", "an instrument list can only be used together with "
                                    "uploaded market data (the synthetic market has its own instruments)"))
            return res
        universe = validate_instruments(instruments, res.issues)
    else:
        universe = dict(synthetic_path.universe if market is None else default_universe)
    if res.errors:
        return res

    market_data = None
    if market is not None:
        market_data = validate_market(market, universe, res.issues)
        if market_data is None:
            return res
        tradable = {s: universe[s] for s in sorted(market_data[1][0])}
    else:
        tradable = dict(universe)

    known_symbols = set(universe)
    known_sectors = {i.sector for i in universe.values()}
    policies, segments = validate_clients(clients, known_symbols, known_sectors, res.issues)
    portfolios, avg_prices = validate_holdings(holdings, policies, tradable, known_symbols, res.issues)
    if res.errors:
        return res
    if not policies:
        res.issues.append(Issue("error", "clients", "no valid clients"))
        return res

    if market_data is not None:
        dates, prices, liquidity, volumes = market_data
        path: MarketPath = build_market_path(tradable, dates, prices, liquidity)
        res.reference_fields = {"avg_purchase_price": avg_prices, "volume": volumes}
    else:
        path = synthetic_path
        res.reference_fields = {"avg_purchase_price": avg_prices}

    day0 = path.days[0]
    c = _Collector(res.issues, "dataset")
    accounts = []
    for cid in sorted(policies):
        policy, pf = policies[cid], portfolios[cid]
        held_prices = {s: day0.true_prices[s] for s in pf.positions}
        nav = pf.cash + sum((q * held_prices[s] for s, q in pf.positions.items()), Decimal(0))
        if nav <= 0:
            c.error(f"{cid}: net asset value is zero (no cash and no holdings)")
            continue
        suitable = suitable_instruments(policy, tradable)
        capacity = investable_capacity(policy, tradable, suitable)
        if not suitable:
            c.warning(f"{cid}: no instrument in this market is suitable, so the client will stay in cash")
        unsuitable = sorted(set(pf.positions) - set(suitable))
        if unsuitable:
            c.warning(f"{cid}: holds {', '.join(unsuitable)}, which the client's policy does not allow buying. "
                      "The agents will sell it through the normal gate; it is never bought again.")
        start = MarketSnapshot(0, {})
        breaches = measure_breaches(pf, policy, MarketSnapshot.from_prices(0, held_prices) if held_prices else start,
                                    tradable)
        if breaches:
            res.pre_run_breaches[cid] = sorted(breaches)
            c.warning(f"{cid}: starts over a limit ({', '.join(sorted(breaches))}). This counts as a passive "
                      "breach (not caused by a trade); the agents trim it through the gate.")
        unquoted = sorted(s for s in pf.positions if s in day0.missing or s not in day0.snapshot.quotes)
        if unquoted:
            c.warning(f"{cid}: no fresh price on day 0 for {', '.join(unquoted)}; the client is frozen until one arrives")
        accounts.append(ClientAccount(cid, segments[cid], "uploaded", policy, pf, tuple(suitable), capacity))
    if res.errors:
        return res
    res.accounts, res.path, res.universe = accounts, path, dict(tradable)
    res.counts = {"clients": len(accounts), "holdings": sum(len(a.initial_portfolio.positions) for a in accounts),
                  "instruments": len(tradable), "trading_days": len(path),
                  "price_rows": sum(len(d.snapshot.quotes) for d in path.days) if market is not None else 0}
    return res


__all__ = ["UploadedMarketPath", "ValidationResult", "validate_dataset", "validate_clients",
           "validate_holdings", "validate_instruments", "validate_market"]
