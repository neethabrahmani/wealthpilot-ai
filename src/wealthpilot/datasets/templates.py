"""Templates and example data, exported from the existing synthetic generator.

Because the rows come from the real ``ClientAccount`` / ``MarketPath`` objects, a template can never
drift from the models. ``python -m wealthpilot.datasets.templates --out examples`` regenerates the
committed example files deterministically.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
from decimal import Decimal
from pathlib import Path
from typing import Iterable, Mapping

from wealthpilot.clients import ClientAccount
from wealthpilot.config import DEFAULT_SCENARIO, Scenario
from wealthpilot.domain import Instrument, Portfolio
from wealthpilot.market import MarketPath, MarketSimulator

from .schema import CASH_SYMBOL, LIMIT_COLUMNS, LIST_SEPARATOR, SCHEMAS

BASE_DATE_ORDINAL = 739253  # 2025-01-02, the first date used for exported trading days


def _iso(day: int) -> str:
    """Trading day index -> a weekday date (weekends skipped), for readable example files."""
    from datetime import date, timedelta
    d, left = date.fromordinal(BASE_DATE_ORDINAL), day
    while left:
        d += timedelta(days=1)
        if d.weekday() < 5:
            left -= 1
    return d.isoformat()


def _fmt(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, Decimal):
        return format(v.normalize(), "f") if v == v.to_integral_value() else str(v)
    return str(v)


# ------------------------------------------------------------------- rows

def client_rows(accounts: Iterable[ClientAccount]) -> list[dict[str, str]]:
    rows = []
    for a in accounts:
        p = a.policy
        row = {
            "client_id": p.client_id, "objective": p.objective.value, "risk_tolerance": str(int(p.risk_tolerance)),
            "horizon_years": str(p.horizon_years), "max_liquidity_days": str(p.max_liquidity_days),
            "max_position_weight": _fmt(p.max_position_weight), "max_sector_weight": _fmt(p.max_sector_weight),
            "min_cash_weight": _fmt(p.min_cash_weight), "max_order_weight": _fmt(p.max_order_weight),
        }
        for col, ac in LIMIT_COLUMNS.items():
            row[col] = _fmt(p.asset_class_limits[ac]) if ac in p.asset_class_limits else ""
        row.update({
            "allow_complex_products": _fmt(p.allow_complex_products),
            "excluded_sectors": LIST_SEPARATOR.join(sorted(p.excluded_sectors)),
            "excluded_symbols": LIST_SEPARATOR.join(sorted(p.excluded_symbols)),
            "trading_suspended": _fmt(p.trading_suspended),
            "segment": a.archetype,
        })
        rows.append(row)
    return rows


def holding_rows(portfolios: Iterable[Portfolio], avg_prices: Mapping[str, Mapping[str, Decimal]] | None = None
                 ) -> list[dict[str, str]]:
    rows = []
    for pf in portfolios:
        rows.append({"client_id": pf.client_id, "symbol": CASH_SYMBOL, "quantity": _fmt(pf.cash),
                     "avg_purchase_price": ""})
        for s, q in pf.positions.items():
            ap = (avg_prices or {}).get(pf.client_id, {}).get(s)
            rows.append({"client_id": pf.client_id, "symbol": s, "quantity": str(q),
                         "avg_purchase_price": _fmt(ap) if ap is not None else ""})
    return rows


def market_rows(path: MarketPath, days: int | None = None) -> list[dict[str, str]]:
    """Published FRESH quotes only (a stale or missing quote becomes a missing row)."""
    rows = []
    for md in path.days[: days or len(path)]:
        for s, q in sorted(md.snapshot.quotes.items()):
            if q.as_of_day == md.day:
                rows.append({"date": _iso(md.day), "symbol": s, "price": _fmt(q.price),
                             "liquidity_days": str(md.liquidity_days[s])})
    return rows


def instrument_rows(universe: Mapping[str, Instrument]) -> list[dict[str, str]]:
    return [{"symbol": i.symbol, "asset_class": i.asset_class.value, "sector": i.sector,
             "risk_rating": str(int(i.risk_rating)), "liquidity_days": str(i.liquidity_days),
             "complex_product": _fmt(i.complex_product), "min_horizon_years": str(i.min_horizon_years)}
            for i in sorted(universe.values(), key=lambda x: x.symbol)]


# ---------------------------------------------------------------- formats

def to_csv(kind: str, rows: list[dict[str, str]]) -> str:
    cols = [c.name for c in SCHEMAS[kind] if not rows or any(c.name in r for r in rows)]
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=cols, lineterminator="\n", extrasaction="raise")
    w.writeheader()
    for r in rows:
        w.writerow({c: r.get(c, "") for c in cols})
    return buf.getvalue()


def to_json(kind: str, rows: list[dict[str, str]]) -> str:
    if kind == "clients":
        recs = []
        for r in rows:
            rec: dict = {k: v for k, v in r.items() if k not in LIMIT_COLUMNS and v != ""}
            rec["asset_class_limits"] = {LIMIT_COLUMNS[c].value: r[c] for c in LIMIT_COLUMNS if r.get(c)}
            for k in ("excluded_sectors", "excluded_symbols"):
                rec[k] = [x for x in r.get(k, "").split(LIST_SEPARATOR) if x]
            for k in ("risk_tolerance", "horizon_years", "max_liquidity_days"):
                rec[k] = int(rec[k])
            for k in ("allow_complex_products", "trading_suspended"):
                rec[k] = rec.get(k) == "true"
            recs.append(rec)
        return json.dumps({"clients": recs}, indent=2)
    if kind == "holdings":
        by: dict[str, dict] = {}
        for r in rows:
            p = by.setdefault(r["client_id"], {"client_id": r["client_id"], "cash": "0", "positions": []})
            if r["symbol"] == CASH_SYMBOL:
                p["cash"] = r["quantity"]
            else:
                pos = {"symbol": r["symbol"], "quantity": int(r["quantity"])}
                if r.get("avg_purchase_price"):
                    pos["avg_purchase_price"] = r["avg_purchase_price"]
                p["positions"].append(pos)
        return json.dumps({"portfolios": list(by.values())}, indent=2)
    key = {"market": "prices", "instruments": "instruments"}[kind]
    return json.dumps({key: rows}, indent=2)


# ------------------------------------------------------------- templates

def blank_template(kind: str, fmt: str) -> str:
    """A template with the header (CSV) or structure (JSON) and two illustrative rows."""
    examples = {
        "clients": [
            {"client_id": "CL001", "objective": "balanced", "risk_tolerance": "3", "horizon_years": "10",
             "max_liquidity_days": "5", "max_position_weight": "0.10", "max_sector_weight": "0.30",
             "min_cash_weight": "0.05", "max_order_weight": "0.10", "limit_equity": "0.60", "limit_bond": "0.50",
             "limit_cash_equivalent": "0.30", "limit_commodity": "", "limit_real_estate": "0.10",
             "limit_alternative": "", "allow_complex_products": "false", "excluded_sectors": "tobacco",
             "excluded_symbols": "", "trading_suspended": "false", "segment": "retail"},
            {"client_id": "CL002", "objective": "capital_preservation", "risk_tolerance": "2", "horizon_years": "3",
             "max_liquidity_days": "2", "max_position_weight": "0.15", "max_sector_weight": "0.40",
             "min_cash_weight": "0.10", "max_order_weight": "0.10", "limit_equity": "", "limit_bond": "0.80",
             "limit_cash_equivalent": "0.50", "limit_commodity": "", "limit_real_estate": "",
             "limit_alternative": "", "allow_complex_products": "false", "excluded_sectors": "",
             "excluded_symbols": "", "trading_suspended": "false", "segment": "retired"},
        ],
        "holdings": [
            {"client_id": "CL001", "symbol": CASH_SYMBOL, "quantity": "250000.00", "avg_purchase_price": ""},
            {"client_id": "CL001", "symbol": "GOVS", "quantity": "200", "avg_purchase_price": "99.50"},
            {"client_id": "CL002", "symbol": CASH_SYMBOL, "quantity": "120000.00", "avg_purchase_price": ""},
        ],
        "market": [
            {"date": "2025-01-02", "symbol": "GOVS", "price": "100.00", "liquidity_days": "1", "volume": "150000"},
            {"date": "2025-01-03", "symbol": "GOVS", "price": "100.12", "liquidity_days": "1", "volume": "98000"},
        ],
        "instruments": [
            {"symbol": "GOVS", "asset_class": "bond", "sector": "government", "risk_rating": "1",
             "liquidity_days": "1", "complex_product": "false", "min_horizon_years": "0"},
            {"symbol": "LGTECH", "asset_class": "equity", "sector": "technology", "risk_rating": "4",
             "liquidity_days": "1", "complex_product": "false", "min_horizon_years": "3"},
        ],
    }[kind]
    return to_csv(kind, examples) if fmt == "csv" else to_json(kind, examples)


def sample_dataset(scenario: Scenario | None = None, n_clients: int = 8, days: int = 126
                   ) -> dict[str, list[dict[str, str]]]:
    """A small, deterministic example built from the synthetic generator.

    Clients are the first ``n_clients`` generated clients. Their holdings are built here
    (generated clients start in cash) and deliberately include a position over its cap and a
    holding the client may not buy, so the preview shows warnings and the run shows the agents
    correcting them through the normal gate.
    """
    scenario = scenario or Scenario.load(DEFAULT_SCENARIO)
    path = MarketSimulator(scenario.market, scenario.market_seed).run()
    from wealthpilot.clients import generate_clients
    accounts = generate_clients(scenario.clients, scenario.market.universe, scenario.client_seed)[:n_clients]
    day0 = path.days[0].true_prices
    portfolios, avg = [], {}
    for k, a in enumerate(accounts):
        cash = a.initial_portfolio.cash
        pos: dict[str, int] = {}
        suitable = list(a.suitable_symbols)
        each = min(Decimal("0.08"), a.policy.max_position_weight * Decimal("0.8"))  # within every cap
        for s in suitable[: 3]:  # a modest starting allocation in the first suitable symbols
            q = int(cash * each / day0[s])
            if q > 0:
                pos[s] = q
        if k == 0 and suitable:  # over the position cap at the start: a passive breach to be trimmed
            s = suitable[-1]
            pos[s] = int(cash * (a.policy.max_position_weight + Decimal("0.05")) / day0[s])
        if k == 1:  # a holding this client may not buy (unsuitable): the agents sell it via the gate
            bad = sorted(set(scenario.market.universe) - set(suitable))
            if bad:
                pos[bad[0]] = int(cash * Decimal("0.03") / day0[bad[0]])
        spent = sum((q * day0[s] for s, q in pos.items()), Decimal(0))
        portfolios.append(Portfolio(a.client_id, cash - spent, pos))
        avg[a.client_id] = {s: day0[s] for s in pos}
    return {
        "clients": client_rows(accounts),
        "holdings": holding_rows(portfolios, avg),
        "market": market_rows(path, days),
        "instruments": instrument_rows(scenario.market.universe),
    }


def write_examples(out: Path) -> list[Path]:
    out.mkdir(parents=True, exist_ok=True)
    written = []
    data = sample_dataset()
    for kind, rows in data.items():
        for fmt, fn in (("csv", to_csv), ("json", to_json)):
            p = out / f"sample_{kind}.{fmt}"
            p.write_text(fn(kind, rows), encoding="utf-8")
            written.append(p)
            t = out / "templates" / f"{kind}_template.{fmt}"
            t.parent.mkdir(exist_ok=True)
            t.write_text(blank_template(kind, fmt), encoding="utf-8")
            written.append(t)
    return written


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Write the example dataset and blank templates")
    ap.add_argument("--out", type=Path, default=Path("examples"))
    args = ap.parse_args(argv)
    for p in write_examples(args.out):
        print(p)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

__all__ = ["blank_template", "client_rows", "holding_rows", "instrument_rows", "market_rows", "sample_dataset",
           "to_csv", "to_json", "write_examples"]
