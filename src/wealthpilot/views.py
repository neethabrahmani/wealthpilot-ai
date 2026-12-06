"""Read-only tables for the dashboard, derived from a finished run (standard library only).

Nothing here recomputes a compliance decision: approvals, rejections and their reasons are read
from the engine's own audit trail, and breach counts come from the orchestrator's accounting.
Passive (market-driven) breaches and trade-created/worsened breaches are always kept apart.
"""

from __future__ import annotations

import json
from collections import Counter
from decimal import Decimal
from typing import Iterable

from wealthpilot.clients import ClientAccount
from wealthpilot.market import MarketPath
from wealthpilot.simulation import SimulationResult


def day_labels(path: MarketPath) -> list[str]:
    dates = getattr(path, "dates", None)
    return [str(d) for d in dates] if dates else [str(d.day) for d in path.days]


def overview(result: SimulationResult, path: MarketPath, audit_verified: bool, safety_failures: list[str]) -> dict:
    c = result.counts
    last = path.days[len(result.series[next(iter(result.series))].nav) - 1] if result.series else None
    total_start = sum(s.nav[0] for s in result.series.values()) if result.series else 0.0
    total_end = sum(s.nav[-1] for s in result.series.values()) if result.series else 0.0
    return {
        "clients": len(result.series), "trading_days": len(path), "last_day": last.day if last else None,
        "total_value_start": total_start, "total_value_end": total_end,
        "orders_filled": c.get("filled", 0), "orders_rejected": c.get("rejected", 0),
        "retries": c.get("retries", 0), "engine_halted": bool(c.get("engine_halted")),
        "audit_verified": audit_verified, "audit_events": c.get("audit_events", 0),
        "trade_created_breach_client_days": c.get("trade_created_breach_client_days", 0),
        "trade_worsened_breach_client_days": c.get("trade_worsened_breach_client_days", 0),
        "trade_breach_client_days_system_view": c.get("trade_breach_client_days_system_view", 0),
        "passive_breach_client_days": c.get("passive_breach_client_days", 0),
        "clients_with_passive_breach": c.get("clients_with_passive_breach", 0),
        "longest_passive_breach_days": c.get("longest_passive_breach_days", 0),
        "client_days_frozen_unverifiable": c.get("client_days_frozen_unverifiable", 0),
        "client_days": c.get("client_days", 0), "stale_holdings_policy": c.get("stale_holdings_policy"),
        "safety_failures": list(safety_failures), "status": "OK" if not safety_failures else "SAFETY FAILURE",
    }


# ---------------------------------------------------------------- analytics

def nav_series(result: SimulationResult) -> dict[str, list[float]]:
    """{client_id: NAV per day} plus 'TOTAL' (values at true prices, as the metrics use)."""
    out = {cid: list(s.nav) for cid, s in sorted(result.series.items())}
    if out:
        out["TOTAL"] = [sum(v) for v in zip(*out.values())]
    return out


def drawdown(values: list[float]) -> list[float]:
    peak, out = float("-inf"), []
    for v in values:
        peak = max(peak, v)
        out.append(v / peak - 1 if peak > 0 else 0.0)
    return out


def cash_weight_series(result: SimulationResult) -> dict[str, list[float]]:
    return {cid: list(s.cash_weight) for cid, s in sorted(result.series.items())}


def final_allocation(result: SimulationResult, path: MarketPath, by: str = "asset_class") -> list[dict]:
    """Holdings at the end of the run, valued at the last day's prices, grouped per client.

    ``by`` is 'asset_class', 'sector' or 'symbol'. Cash is its own group.
    """
    last = path.days[len(next(iter(result.series.values())).nav) - 1] if result.series else path.days[-1]
    universe = path.universe
    rows = []
    for cid in sorted(result.series):
        pf = result.engine.portfolio(cid)
        groups: dict[str, Decimal] = {"cash": pf.cash}
        for s, q in pf.positions.items():
            inst = universe[s]
            key = {"asset_class": inst.asset_class.value, "sector": inst.sector, "symbol": s}[by]
            groups[key] = groups.get(key, Decimal(0)) + q * last.true_prices[s]
        nav = sum(groups.values(), Decimal(0))
        for g, v in sorted(groups.items()):
            rows.append({"client": cid, "group": g, "value": float(v), "weight": float(v / nav) if nav else 0.0})
    return rows


def aggregate_allocation(rows: Iterable[dict]) -> list[dict]:
    tot: Counter = Counter()
    for r in rows:
        tot[r["group"]] += r["value"]
    s = sum(tot.values())
    return [{"group": g, "value": v, "weight": v / s if s else 0.0} for g, v in sorted(tot.items())]


def client_table(result: SimulationResult, accounts: list[ClientAccount]) -> list[dict]:
    acc = {a.client_id: a for a in accounts}
    rows = []
    for cid, m in sorted(result.per_client.items()):
        a, s = acc.get(cid), result.series[cid]
        p = a.policy if a else None
        rows.append({
            "client": cid, "segment": a.archetype if a else "",
            "objective": p.objective.value if p else "", "risk_tolerance": int(p.risk_tolerance) if p else None,
            "nav_start": s.nav[0] if s.nav else None, "nav_end": s.nav[-1] if s.nav else None,
            **{k: m.get(k) for k in ("ann_return", "ann_vol", "sharpe", "max_drawdown", "turnover",
                                     "avg_cash_weight", "vol_to_budget")},
            "fills": s.fills, "rejections": s.rejections,
            "passive_breach_days": s.passive_breach_days, "longest_passive_breach": s.longest_passive_breach,
            "trade_breach_days": s.trade_breach_days,
        })
    return rows


# --------------------------------------------------------------- compliance

def decisions(result: SimulationResult) -> list[dict]:
    """Every gate decision (approved or rejected) plus pre-gate rejections, from the audit trail."""
    rows = []
    for e in result.engine.audit.events:
        if e.kind == "DECISION":
            p = e.payload
            failed = [f"{r['rule']}: {r['detail']}" for r in p["results"] if not r["passed"]]
            rows.append(_order_row(e, p["order"], p["verdict"], failed))
        elif e.kind in ("ORDER_REJECTED", "ORDER_ERROR"):
            p = e.payload
            reasons = p.get("reasons") or [p.get("error", "")]
            rows.append(_order_row(e, p["order"], "rejected", [str(x) for x in reasons]))
    return rows


def _order_row(e, order: dict, verdict: str, reasons: list[str]) -> dict:
    return {"seq": e.seq, "day": e.day, "client": order.get("client_id"), "order_id": order.get("order_id"),
            "side": order.get("side"), "symbol": order.get("symbol"), "quantity": order.get("quantity"),
            "verdict": verdict, "reasons": "; ".join(reasons)}


def fills(result: SimulationResult) -> list[dict]:
    rows = []
    for e in result.engine.audit.of_kind("FILL"):
        f = e.payload["fill"]
        rows.append({"seq": e.seq, "day": e.day, "client": f["client_id"], "order_id": f["order_id"],
                     "side": f["side"], "symbol": f["symbol"], "quantity": f["quantity"], "price": float(Decimal(f["price"])),
                     "notional": float(Decimal(f["notional"])), "fee": float(Decimal(f["fee"])),
                     "cash_after": float(Decimal(e.payload["cash_after"]))})
    return rows


def rejection_reasons(result: SimulationResult) -> list[dict]:
    """Failed rule codes across all rejected orders (one order can fail several rules)."""
    cnt: Counter = Counter()
    for e in result.engine.audit.events:
        if e.kind == "DECISION" and e.payload["verdict"] == "rejected":
            for r in e.payload["results"]:
                if not r["passed"]:
                    cnt[r["rule"]] += 1
        elif e.kind in ("ORDER_REJECTED", "ORDER_ERROR"):
            for r in e.payload.get("reasons") or ["ORDER_ERROR"]:
                cnt[str(r)] += 1
    return [{"rule": k, "count": v} for k, v in cnt.most_common()]


def breach_table(result: SimulationResult) -> list[dict]:
    return [{"client": cid, "passive_breach_days": s.passive_breach_days,
             "longest_passive_episode_days": s.longest_passive_breach,
             "trade_created_or_worsened_days": s.trade_breach_days}
            for cid, s in sorted(result.series.items())]


# -------------------------------------------------------------------- audit

def _event_client(kind: str, p: dict) -> str | None:
    for key in ("order", "fill", "policy", "portfolio"):
        if isinstance(p.get(key), dict) and p[key].get("client_id"):
            return p[key]["client_id"]
    for key in ("client_id", "client"):  # MONITOR events use "client"
        if isinstance(p.get(key), str):
            return p[key]
    return None


def _summary(kind: str, p: dict) -> str:
    if kind == "DECISION":
        o = p["order"]
        return f"{p['verdict']}: {o['side']} {o['quantity']} {o['symbol']}"
    if kind == "FILL":
        f = p["fill"]
        return f"filled {f['side']} {f['quantity']} {f['symbol']} @ {f['price']} (fee {f['fee']})"
    if kind == "MONITOR":
        return ", ".join(f"{k}={v}" for k, v in sorted(p.items()) if k != "client")[:160]
    if kind == "CLIENT_REGISTERED":
        return f"registered; cash {p['portfolio']['cash']}, {len(p['portfolio']['positions'])} holdings"
    if kind in ("ORDER_REJECTED", "ORDER_ERROR"):
        return f"rejected before the gate: {p.get('reasons') or p.get('error')}"
    if kind == "INVARIANT_VIOLATION":
        return f"POST-TRADE INVARIANT VIOLATION: {p.get('violations')}"
    return json.dumps(p, sort_keys=True)[:160]


def audit_rows(result: SimulationResult, kinds: set[str] | None = None, client: str | None = None,
               day_from: int | None = None, day_to: int | None = None) -> list[dict]:
    rows = []
    for e in result.engine.audit.events:
        if kinds and e.kind not in kinds:
            continue
        if day_from is not None and e.day < day_from or day_to is not None and e.day > day_to:
            continue
        p = e.payload
        cid = _event_client(e.kind, p)
        if client and cid != client:
            continue
        rows.append({"seq": e.seq, "day": e.day, "kind": e.kind, "client": cid or "",
                     "summary": _summary(e.kind, p), "hash": e.hash[:16], "prev_hash": e.prev_hash[:16]})
    return rows


def audit_event(result: SimulationResult, seq: int) -> dict:
    e = result.engine.audit.events[seq]
    return {"seq": e.seq, "day": e.day, "kind": e.kind, "hash": e.hash, "prev_hash": e.prev_hash,
            "payload": e.payload}
